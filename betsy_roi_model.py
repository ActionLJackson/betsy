#!/usr/bin/env python3
"""
Betsy Cross-Sport Foundation ROI Model (`betsy_roi_model.py`)
=============================================================
Trains and serves a walk-forward gradient-boosted microstructure + expert-consensus
foundation model using `sports.data` (120k+ graded games) and `temp.picks` (14.5k+ graded
VSiN expert picks).

Key design principles:
1. Side-Normalized Feature Representation:
   Every candidate play `(game_row, market, pick)` is projected onto the perspective of the
   selected `pick` (`home`/`away` for spread & moneyline, `over`/`under` for total).
   Team names are never memorized; the model learns universal cross-sport market
   microstructure (handle vs. ticket gaps, Circa-vs-retail divergence, Pikkit oriented
   line movement & RLM, bet-size liquidity, cross-market synergy, and walk-forward
   Bayesian expert skill).
2. Strictly Chronological Walk-Forward Training & Evaluation:
   Games are sorted by `date`. Expert historical ROI priors are updated strictly walk-forward
   (only completed games prior to the current game's date are used). Out-of-sample metrics
   are recorded on the chronological holdout window and stored in the model artifact.
3. Score Calibration (0.0 - 10.0 scale):
   Calibrated so that `>= 7.77` represents the high-conviction positive-ROI tier
   (matching Betsy's 7.77 top tier threshold), `5.0` represents neutral (0% edge), and
   `<= 3.0` represents strong negative-EV public traps (fade candidates).
"""

import math
import os
import re
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

import joblib
import numpy as np

REPO_DIR = Path(__file__).resolve().parent
DEFAULT_MODEL_PATH = REPO_DIR / "models" / "betsy_roi_foundation.joblib"

SPORT_CODES = [
    "NFL",
    "NBA",
    "MLB",
    "NHL",
    "CFB",
    "CBB",
    "WNBA",
    "UFC",
    "SOC",
    "TEN",
    "EUR",
    "OTHER",
]
SPORT_TO_IDX = {s: i for i, s in enumerate(SPORT_CODES)}
MAJOR_US_SPORTS = {"NFL", "NBA", "MLB", "NHL", "CFB", "CBB", "WNBA", "UFC"}

FEATURE_NAMES = [
    # Market & side identity
    "market_is_spread",
    "market_is_ml",
    "market_is_total",
    "is_home_or_over",
    "sport_idx",
    "is_major_us_sport",
    "is_tennis",
    "is_soccer",
    # Per-book side cash, tickets, and gap (oriented toward selected pick)
    "dk_side_tix",
    "dk_side_cash",
    "dk_side_gap",
    "circa_side_tix",
    "circa_side_cash",
    "circa_side_gap",
    "pk_side_tix",
    "pk_side_cash",
    "pk_side_gap",
    "sbd_side_tix",
    "sbd_side_cash",
    "sbd_side_gap",
    "pp_side_tix",
    "pp_side_cash",
    "pp_side_gap",
    "legacy_side_tix",
    "legacy_side_cash",
    "legacy_side_gap",
    # Multi-book consensus aggregates
    "source_count",
    "modern_source_count",
    "side_combined_gap",
    "side_avg_gap",
    "side_max_gap",
    "side_min_gap",
    "side_std_gap",
    "side_mean_cash",
    "side_mean_tix",
    "books_pos_gap_count",
    "books_neg_gap_count",
    "book_agreement_ratio",
    # Sharp vs public book divergences
    "circa_vs_dk_cash_div",
    "circa_vs_public_tix_div",
    "pk_vs_dk_cash_div",
    # Pikkit line movement, RLM & liquidity
    "side_lm_pk",
    "abs_lm_pk",
    "is_rlm_toward_pick",
    "is_reverse_sharp_rlm",
    "lm_x_gap_synergy",
    "log_volume",
    "log_num_bets",
    "avg_bet_size",
    # Cross-market synergy (e.g. spread + ML agreement on same side)
    "other_market_side_avg_gap",
    "other_market_side_lm",
    "combined_side_markets_gap",
    # Line, underdog/favorite & implied odds context
    "side_line_val",
    "is_underdog",
    "implied_breakeven_prob",
    "unit_win_payout",
    # VSiN expert consensus & walk-forward expert ROI
    "vsin_for_count",
    "vsin_against_count",
    "vsin_net_count",
    "vsin_for_skill_roi",
    "vsin_against_skill_roi",
    "vsin_ai_score_mean",
]


def _to_float(val):
    if val is None or val == "":
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (ValueError, TypeError):
        return None


def _valid_pct(val):
    f = _to_float(val)
    if f is None or f < 0.0 or f > 100.0:
        return None
    return f


def normalize_sport_code(sport_raw):
    s = str(sport_raw or "").upper().strip()
    if not s:
        return "OTHER"
    if s.startswith("TEN") or s in ("ATP", "WTA"):
        return "TEN"
    if s.startswith("SOC") or "SOCCER" in s or "EURO 20" in s or "FIFA" in s or "MLS" in s:
        return "SOC"
    if s.startswith("EUR"):
        return "EUR"
    if s in ("UFC", "MMA", "PFL"):
        return "UFC"
    if s in SPORT_TO_IDX:
        return s
    return "OTHER"


def american_odds_to_prob_and_payout(odds_val, default_odds=-110.0):
    """
    Converts American odds (or decimal odds if in 1.01..15.0) into
    (implied_breakeven_probability, net_unit_payout_on_1u_risk, clean_american_odds).
    Clamps extreme moneylines to realistic bounds for stable ROI training.
    """
    f = _to_float(odds_val)
    if f is None or f == 0.0:
        f = default_odds
    elif 1.01 <= f <= 15.0:
        if f < 2.0:
            f = -100.0 / (f - 1.0)
        else:
            f = (f - 1.0) * 100.0

    if 0 < f < 100:
        f = 100.0
    elif -100 < f < 0:
        f = -100.0
    f = max(-500.0, min(450.0, f))

    if f < 0:
        abs_o = abs(f)
        prob = abs_o / (abs_o + 100.0)
        payout = 100.0 / abs_o
    else:
        prob = 100.0 / (f + 100.0)
        payout = f / 100.0
    return prob, payout, f


def resolve_side_odds_and_line(raw, market, pick):
    """
    Determines (side_line_value, american_odds, implied_prob, unit_payout)
    for `(raw, market, pick)`.
    """
    market = (market or "spread").lower().strip()
    pick = (pick or "home").lower().strip()

    if market == "spread":
        line_val = (
            _to_float(raw.get("close_spread_pk"))
            if _to_float(raw.get("close_spread_pk")) is not None
            else (
                _to_float(raw.get("line_spread_dk"))
                if _to_float(raw.get("line_spread_dk")) is not None
                else _to_float(raw.get("close"))
            )
        )
        if line_val is not None:
            side_line = line_val if pick == "home" else -line_val
        else:
            side_line = 0.0

        juice = (
            _to_float(raw.get("juice_spread"))
            or _to_float(raw.get("juice_spread_dk"))
            or _to_float(raw.get("juice_spread_mgm"))
            or -110.0
        )
        if juice < -250 or juice > 250:
            juice = -110.0
        prob, payout, clean_odds = american_odds_to_prob_and_payout(juice, -110.0)
        return side_line, clean_odds, prob, payout

    if market == "total":
        line_val = (
            _to_float(raw.get("close_total_pk"))
            if _to_float(raw.get("close_total_pk")) is not None
            else (
                _to_float(raw.get("line_total_dk"))
                if _to_float(raw.get("line_total_dk")) is not None
                else (_to_float(raw.get("close_t")) or _to_float(raw.get("total")) or 0.0)
            )
        )
        juice = (
            _to_float(raw.get("juice_total"))
            or _to_float(raw.get("juice_total_dk"))
            or _to_float(raw.get("juice_total_mgm"))
            or -110.0
        )
        if juice < -250 or juice > 250:
            juice = -110.0
        prob, payout, clean_odds = american_odds_to_prob_and_payout(juice, -110.0)
        return float(line_val or 0.0), clean_odds, prob, payout

    # Moneyline
    home_ml = (
        _to_float(raw.get("close_ml_pk"))
        if _to_float(raw.get("close_ml_pk")) not in (None, 0.0)
        else (
            _to_float(raw.get("line_moneyline_dk"))
            if _to_float(raw.get("line_moneyline_dk")) not in (None, 0.0)
            else _to_float(raw.get("close_ml"))
        )
    )
    if home_ml is not None and 1.01 <= home_ml <= 20.0:
        home_ml = -round(100.0 / (home_ml - 1.0)) if home_ml < 2.0 else round((home_ml - 1.0) * 100.0)

    if home_ml is None or home_ml == 0.0 or abs(home_ml) < 100:
        sp = _to_float(raw.get("close_spread_pk")) or _to_float(raw.get("line_spread_dk")) or _to_float(raw.get("close"))
        if sp is not None and sp != 0:
            home_ml = -110.0 - (abs(sp) * 18.0) if sp < 0 else 100.0 + (abs(sp) * 16.0)
        else:
            home_ml = -110.0

    if pick == "home":
        side_ml = home_ml
    else:
        if abs(home_ml) <= 105:
            side_ml = -home_ml
        elif home_ml > 0:
            side_ml = -round(home_ml * 1.10)
        else:
            side_ml = round(abs(home_ml) * 0.90)

    prob, payout, clean_odds = american_odds_to_prob_and_payout(side_ml, -110.0)
    return clean_odds, clean_odds, prob, payout


def _extract_market_side_splits(raw, market, pick, include_legacy=True):
    """
    Returns per-book `(side_tix, side_cash, side_gap)` oriented toward `pick`
    (`side_gap = side_cash - side_tix`).
    """
    market = (market or "spread").lower().strip()
    pick = (pick or "home").lower().strip()
    sport_norm = normalize_sport_code(raw.get("sport"))
    is_ten_or_soc = sport_norm in ("TEN", "SOC")

    if market == "total":
        std_is_pick = (pick == "over")
        pk_is_pick = (pick == "over")
        col_specs = {
            "dk": ("tickets_dk_t", "cash_dk_t", std_is_pick),
            "circa": ("tickets_circa_t", "cash_circa_t", std_is_pick),
            "pk": ("tickets_pk_t", "cash_pk_t", pk_is_pick),
            "sbd": ("tickets_sbd_t", "cash_sbd_t", std_is_pick),
            "pp": ("tickets_pp_t", "cash_pp_t", std_is_pick),
            "legacy": ("tickets_t", "cash_t", std_is_pick),
        }
    elif market == "moneyline":
        std_is_pick = (pick == "away")
        pk_is_pick = (pick == "home")
        col_specs = {
            "dk": ("tickets_dk_ml", "cash_dk_ml", std_is_pick),
            "circa": ("tickets_circa_ml", "cash_circa_ml", std_is_pick),
            "pk": ("tickets_pk_ml", "cash_pk_ml", pk_is_pick),
            "sbd": ("tickets_sbd_ml", "cash_sbd_ml", std_is_pick),
            "pp": ("tickets_pp_ml", "cash_pp_ml", std_is_pick),
            "legacy": ("tickets_pg_ml", "cash_pg_ml", std_is_pick),
        }
    else:  # spread
        std_is_pick = (pick == "away")
        pk_is_pick = (pick == "home")
        col_specs = {
            "dk": ("tickets_dk", "cash_dk", std_is_pick),
            "circa": ("tickets_circa", "cash_circa", std_is_pick),
            "pk": ("tickets_pk", "cash_pk", pk_is_pick),
            "sbd": ("tickets_sbd", "cash_sbd", std_is_pick),
            "pp": ("tickets_pp", "cash_pp", std_is_pick),
            "legacy": ("tickets", "cash", std_is_pick),
        }

    books = {}
    for bkey, (t_col, c_col, is_pick_dir) in col_specs.items():
        if bkey == "pp" and is_ten_or_soc:
            books[bkey] = (None, None, None)
            continue
        if bkey == "legacy" and not include_legacy:
            books[bkey] = (None, None, None)
            continue

        t_raw = _valid_pct(raw.get(t_col))
        c_raw = _valid_pct(raw.get(c_col))
        if t_raw is None or c_raw is None:
            books[bkey] = (None, None, None)
            continue
        if bkey in ("dk", "legacy") and market in ("spread", "total") and t_raw == 0 and c_raw == 0:
            books[bkey] = (None, None, None)
            continue

        side_t = t_raw if is_pick_dir else (100.0 - t_raw)
        side_c = c_raw if is_pick_dir else (100.0 - c_raw)
        side_g = side_c - side_t
        books[bkey] = (side_t, side_c, side_g)

    return books


def _parse_vsin_pick_target_fast(pick_text, is_prop, home_team, away_team):
    """
    Lightweight, fast resolver for VSiN pick text -> (market, side_pick).
    """
    if is_prop:
        return None, None
    pt = str(pick_text or "")
    if not pt:
        return None, None
    low = pt.lower()
    if "over" in low and ("total" in low or "sets" in low or re.search(r"\bover\s*\(?\d", low)):
        return "total", "over"
    if "under" in low and ("total" in low or "sets" in low or re.search(r"\bunder\s*\(?\d", low)):
        return "total", "under"

    if "moneyline" in low or "money line" in low or " ml" in low:
        mkt = "moneyline"
    else:
        mkt = "spread"

    h_low = str(home_team or "").lower().strip()
    a_low = str(away_team or "").lower().strip()
    # Extract team portion before odds/line parens
    m = re.search(r"-\s*([A-Za-z0-9\s/.'\-]+?)\s*\(\s*[+-]", pt)
    cand = (m.group(1).split(" - ")[-1].strip().lower() if m else low)

    h_tokens = [w for w in re.findall(r"[a-z0-9]+", h_low) if len(w) > 2]
    a_tokens = [w for w in re.findall(r"[a-z0-9]+", a_low) if len(w) > 2]
    h_hit = bool(h_low and (h_low in cand or (h_tokens and h_tokens[-1] in cand)))
    a_hit = bool(a_low and (a_low in cand or (a_tokens and a_tokens[-1] in cand)))

    if a_hit and not h_hit:
        return mkt, "away"
    if h_hit and not a_hit:
        return mkt, "home"
    return mkt, None


def extract_play_features(raw, market, pick, vsin_picks=None, expert_priors=None):
    """
    Extracts the 54-dimensional side-normalized feature vector and rich metadata dict
    for `(raw, market, pick)`.
    """
    market = (market or "spread").lower().strip()
    pick = (pick or "home").lower().strip()
    sport_norm = normalize_sport_code(raw.get("sport"))
    sport_idx = float(SPORT_TO_IDX.get(sport_norm, SPORT_TO_IDX["OTHER"]))

    books = _extract_market_side_splits(raw, market, pick, include_legacy=True)

    # Modern sources are dk, circa, pk, sbd, pp
    modern_keys = ("dk", "circa", "pk", "sbd", "pp")
    modern_gaps = [books[k][2] for k in modern_keys if books[k][2] is not None]
    modern_tix = [books[k][0] for k in modern_keys if books[k][0] is not None]
    modern_cash = [books[k][1] for k in modern_keys if books[k][1] is not None]

    # Use modern sources when at least 1 modern source exists; fallback to legacy when historical game only has legacy
    if modern_gaps:
        active_gaps = modern_gaps
        active_tix = modern_tix
        active_cash = modern_cash
    elif books["legacy"][2] is not None:
        active_gaps = [books["legacy"][2]]
        active_tix = [books["legacy"][0]]
        active_cash = [books["legacy"][1]]
    else:
        active_gaps = []
        active_tix = []
        active_cash = []

    source_count = float(len(active_gaps))
    modern_source_count = float(len(modern_gaps))
    side_combined_gap = float(sum(active_gaps)) if active_gaps else 0.0
    side_avg_gap = float(side_combined_gap / len(active_gaps)) if active_gaps else 0.0
    side_max_gap = float(max(active_gaps)) if active_gaps else 0.0
    side_min_gap = float(min(active_gaps)) if active_gaps else 0.0
    side_std_gap = float(np.std(active_gaps)) if len(active_gaps) >= 2 else 0.0
    side_mean_cash = float(sum(active_cash) / len(active_cash)) if active_cash else 50.0
    side_mean_tix = float(sum(active_tix) / len(active_tix)) if active_tix else 50.0

    pos_books = sum(1 for g in active_gaps if g >= 4.0)
    neg_books = sum(1 for g in active_gaps if g <= -4.0)
    book_agreement_ratio = float(pos_books - neg_books) / max(source_count, 1.0)

    # Divergences
    circa_c = books["circa"][1]
    dk_c = books["dk"][1]
    pk_c = books["pk"][1]
    circa_vs_dk_cash_div = float(circa_c - dk_c) if (circa_c is not None and dk_c is not None) else 0.0
    circa_vs_public_tix_div = float(circa_c - side_mean_tix) if (circa_c is not None and active_tix) else 0.0
    pk_vs_dk_cash_div = float(pk_c - dk_c) if (pk_c is not None and dk_c is not None) else 0.0

    # Pikkit Line Movement oriented toward selected pick
    if market == "total":
        raw_lm = _to_float(raw.get("lm_total_change_pk"))
        lm_dir = 1.0 if pick == "over" else -1.0
    elif market == "moneyline":
        raw_lm = _to_float(raw.get("lm_ml_change_pk"))
        lm_dir = 1.0 if pick == "home" else -1.0
    else:
        raw_lm = _to_float(raw.get("lm_spread_change_pk"))
        lm_dir = 1.0 if pick == "home" else -1.0

    side_lm_pk = (raw_lm * lm_dir) if raw_lm is not None else 0.0
    abs_lm_pk = abs(side_lm_pk)
    is_rlm_toward_pick = 1.0 if (side_lm_pk >= 1.95 and side_mean_tix < 50.0) else 0.0
    is_reverse_sharp_rlm = 1.0 if (side_combined_gap >= 10.0 and side_lm_pk <= -1.95) else 0.0
    lm_x_gap_synergy = (side_lm_pk * side_avg_gap) / 100.0

    # Liquidity / Volume
    vol_pk = _to_float(raw.get("total_wagered_pk")) or 0.0
    vol_leg = _to_float(raw.get("wager_sum")) or 0.0
    vol = max(vol_pk, vol_leg, 0.0)
    bets_pk = _to_float(raw.get("num_bets_pk")) or 0.0
    bets_leg = _to_float(raw.get("raw_tix_sum")) or 0.0
    bets = max(bets_pk, bets_leg, 0.0)

    log_volume = math.log10(vol + 1.0) if vol > 0 else 0.0
    log_num_bets = math.log10(bets + 1.0) if bets > 0 else 0.0
    avg_bet_size = (vol / bets) if (vol > 0 and bets > 0) else 0.0

    # Cross-market synergy (Spread <-> Moneyline for side picks)
    other_market_side_avg_gap = 0.0
    other_market_side_lm = 0.0
    if market in ("spread", "moneyline") and pick in ("home", "away"):
        other_mkt = "moneyline" if market == "spread" else "spread"
        other_books = _extract_market_side_splits(raw, other_mkt, pick, include_legacy=True)
        other_mod_gaps = [other_books[k][2] for k in modern_keys if other_books[k][2] is not None]
        if not other_mod_gaps and other_books["legacy"][2] is not None:
            other_mod_gaps = [other_books["legacy"][2]]
        if other_mod_gaps:
            other_market_side_avg_gap = float(sum(other_mod_gaps) / len(other_mod_gaps))
        other_lm_col = "lm_ml_change_pk" if other_mkt == "moneyline" else "lm_spread_change_pk"
        raw_other_lm = _to_float(raw.get(other_lm_col))
        if raw_other_lm is not None:
            other_market_side_lm = raw_other_lm if pick == "home" else -raw_other_lm

    combined_side_markets_gap = side_avg_gap + other_market_side_avg_gap

    # Line, Underdog & Implied Breakeven Odds
    side_line_val, side_odds, implied_prob, unit_payout = resolve_side_odds_and_line(raw, market, pick)
    if market == "spread":
        is_underdog = 1.0 if side_line_val > 0 else 0.0
    elif market == "moneyline":
        is_underdog = 1.0 if side_odds > 100 else 0.0
    else:
        is_underdog = 0.0

    # VSiN Expert Consensus & Walk-Forward Historical Expert ROI
    vsin_for_count = 0.0
    vsin_against_count = 0.0
    for_rois = []
    against_rois = []
    ai_scores = []

    if vsin_picks:
        home_team = raw.get("home_team")
        away_team = raw.get("away_team")
        opp_pick = (
            ("away" if pick == "home" else "home")
            if market in ("spread", "moneyline")
            else ("under" if pick == "over" else "over")
        )
        for vp in vsin_picks:
            p_mkt = vp.get("resolved_market")
            p_side = vp.get("resolved_pick")
            if not p_mkt or not p_side:
                p_txt = vp.get("pick_text") or vp.get("full_text") or vp.get("text") or ""
                p_prop = bool(vp.get("prop") or vp.get("is_prop"))
                p_mkt, p_side = _parse_vsin_pick_target_fast(p_txt, p_prop, home_team, away_team)
            if not p_mkt or not p_side:
                continue

            # Match either exact market or same side (spread/moneyline)
            matches_domain = (p_mkt == market) or (market in ("spread", "moneyline") and p_mkt in ("spread", "moneyline"))
            if not matches_domain:
                continue

            exp_name = str(vp.get("expert_name") or vp.get("expert") or "").strip()
            exp_roi = 0.0
            if expert_priors and exp_name:
                exp_roi = expert_priors.get((exp_name, sport_norm), expert_priors.get((exp_name, "ALL"), 0.0))

            sc = _to_float(vp.get("average_score") or vp.get("score"))
            if p_side == pick:
                vsin_for_count += 1.0
                for_rois.append(exp_roi)
                if sc is not None and sc > 0:
                    ai_scores.append(sc)
            elif p_side == opp_pick:
                vsin_against_count += 1.0
                against_rois.append(exp_roi)

    vsin_net_count = vsin_for_count - vsin_against_count
    vsin_for_skill_roi = float(sum(for_rois) / len(for_rois)) if for_rois else 0.0
    vsin_against_skill_roi = float(sum(against_rois) / len(against_rois)) if against_rois else 0.0
    vsin_ai_score_mean = float(sum(ai_scores) / len(ai_scores)) if ai_scores else 5.0

    def _bval(bkey, idx):
        v = books[bkey][idx]
        if v is not None:
            return float(v)
        return 0.0 if idx == 2 else 50.0

    vec = np.array(
        [
            1.0 if market == "spread" else 0.0,
            1.0 if market == "moneyline" else 0.0,
            1.0 if market == "total" else 0.0,
            1.0 if pick in ("home", "over") else 0.0,
            sport_idx,
            1.0 if sport_norm in MAJOR_US_SPORTS else 0.0,
            1.0 if sport_norm == "TEN" else 0.0,
            1.0 if sport_norm == "SOC" else 0.0,
            _bval("dk", 0),
            _bval("dk", 1),
            _bval("dk", 2),
            _bval("circa", 0),
            _bval("circa", 1),
            _bval("circa", 2),
            _bval("pk", 0),
            _bval("pk", 1),
            _bval("pk", 2),
            _bval("sbd", 0),
            _bval("sbd", 1),
            _bval("sbd", 2),
            _bval("pp", 0),
            _bval("pp", 1),
            _bval("pp", 2),
            _bval("legacy", 0),
            _bval("legacy", 1),
            _bval("legacy", 2),
            source_count,
            modern_source_count,
            side_combined_gap,
            side_avg_gap,
            side_max_gap,
            side_min_gap,
            side_std_gap,
            side_mean_cash,
            side_mean_tix,
            float(pos_books),
            float(neg_books),
            book_agreement_ratio,
            circa_vs_dk_cash_div,
            circa_vs_public_tix_div,
            pk_vs_dk_cash_div,
            side_lm_pk,
            abs_lm_pk,
            is_rlm_toward_pick,
            is_reverse_sharp_rlm,
            lm_x_gap_synergy,
            log_volume,
            log_num_bets,
            avg_bet_size,
            other_market_side_avg_gap,
            other_market_side_lm,
            combined_side_markets_gap,
            float(side_line_val),
            is_underdog,
            float(implied_prob),
            float(unit_payout),
            vsin_for_count,
            vsin_against_count,
            vsin_net_count,
            vsin_for_skill_roi,
            vsin_against_skill_roi,
            vsin_ai_score_mean,
        ],
        dtype=np.float64,
    )

    meta = {
        "sport": sport_norm,
        "market": market,
        "pick": pick,
        "books": books,
        "source_count": int(source_count),
        "modern_source_count": int(modern_source_count),
        "side_combined_gap": round(side_combined_gap, 1),
        "side_avg_gap": round(side_avg_gap, 1),
        "side_mean_cash": round(side_mean_cash, 1),
        "side_mean_tix": round(side_mean_tix, 1),
        "pos_books": pos_books,
        "neg_books": neg_books,
        "circa_vs_dk_cash_div": round(circa_vs_dk_cash_div, 1) if (circa_c is not None and dk_c is not None) else None,
        "side_lm_pk": round(side_lm_pk, 1),
        "is_rlm_toward_pick": bool(is_rlm_toward_pick),
        "is_reverse_sharp_rlm": bool(is_reverse_sharp_rlm),
        "volume": vol,
        "num_bets": int(bets),
        "avg_bet_size": round(avg_bet_size, 2) if (vol > 0 and bets > 0) else None,
        "other_market_side_avg_gap": round(other_market_side_avg_gap, 1),
        "side_line_val": side_line_val,
        "side_odds": side_odds,
        "implied_prob": implied_prob,
        "unit_payout": unit_payout,
        "vsin_for_count": int(vsin_for_count),
        "vsin_against_count": int(vsin_against_count),
        "vsin_for_skill_roi": round(vsin_for_skill_roi * 100.0, 1),
        "vsin_against_skill_roi": round(vsin_against_skill_roi * 100.0, 1),
    }
    return vec, meta


def grade_historical_market(raw, market, normalize_ot_to_regulation=False):
    """
    Grades `market` ('spread', 'moneyline', 'total') for a historical `sports.data` row.
    Returns 'home' / 'away' / 'over' / 'under' / 'push' / None.

    When `normalize_ot_to_regulation=True` (used for model training):
    - Overtime games (`is_overtime IS TRUE` or regulation score != final score) are NEVER
      trained on raw OT scores or OT-graded `cover`/`cover_ml`/`cover_t`.
    - Instead, if `home_reg_score` and `away_reg_score` are populated, the market is graded
      strictly against the regulation score (`home_reg_score`, `away_reg_score`).
    - If an OT game lacks `home_reg_score` / `away_reg_score`, returns `None` so the sample
      is excluded from training completely.
    """
    market = (market or "").lower().strip()
    sport_norm = normalize_sport_code(raw.get("sport"))
    is_tennis = sport_norm == "TEN"

    away_score = _to_float(raw.get("away_score"))
    home_score = _to_float(raw.get("home_score"))
    away_reg = _to_float(raw.get("away_reg_score"))
    home_reg = _to_float(raw.get("home_reg_score"))

    went_to_ot = bool(raw.get("is_overtime"))
    if (
        not went_to_ot
        and not is_tennis
        and home_reg is not None
        and away_reg is not None
        and home_score is not None
        and away_score is not None
        and (home_reg != home_score or away_reg != away_score)
    ):
        went_to_ot = True

    if normalize_ot_to_regulation and went_to_ot:
        if is_tennis or home_reg is None or away_reg is None:
            return None
        if market == "moneyline":
            if home_reg > away_reg:
                return "home"
            if away_reg > home_reg:
                return "away"
            return "push"
        if market == "total":
            line_t = (
                _to_float(raw.get("close_total_pk"))
                or _to_float(raw.get("line_total_dk"))
                or _to_float(raw.get("close_t"))
                or _to_float(raw.get("total"))
            )
            if line_t is None or line_t <= 0:
                return None
            tot = home_reg + away_reg
            if abs(tot - line_t) < 1e-3:
                return "push"
            return "over" if tot > line_t else "under"
        if market == "spread":
            line_sp = (
                _to_float(raw.get("close_spread_pk"))
                if _to_float(raw.get("close_spread_pk")) is not None
                else (
                    _to_float(raw.get("line_spread_dk"))
                    if _to_float(raw.get("line_spread_dk")) is not None
                    else _to_float(raw.get("close"))
                )
            )
            if line_sp is None:
                return None
            diff = (home_reg + line_sp) - away_reg
            if abs(diff) < 1e-3:
                return "push"
            return "home" if diff > 0 else "away"
        return None

    if market == "moneyline":
        cov_ml = raw.get("cover_ml")
        if cov_ml is not None:
            if isinstance(cov_ml, str) and cov_ml.lower() in ("home", "away", "push"):
                return cov_ml.lower()
            f_cml = _to_float(cov_ml)
            if f_cml is not None:
                if f_cml > 0:
                    return "home"
                if f_cml < 0:
                    return "away"
                return "push"
        if is_tennis and home_reg is not None and away_reg is not None and (home_reg > 0 or away_reg > 0):
            if home_reg > away_reg:
                return "home"
            if away_reg > home_reg:
                return "away"
            return "push"
        if home_score is not None and away_score is not None:
            if home_score > away_score:
                return "home"
            if away_score > home_score:
                return "away"
            return "push"
        return None

    if market == "total":
        cov_t = raw.get("cover_t")
        if cov_t is not None:
            if isinstance(cov_t, str) and cov_t.lower() in ("over", "under", "push"):
                return cov_t.lower()
            f_ct = _to_float(cov_t)
            if f_ct is not None:
                if f_ct > 0:
                    return "over"
                if f_ct < 0:
                    return "under"
                return "push"
        if home_score is None or away_score is None:
            return None
        line_t = (
            _to_float(raw.get("close_total_pk"))
            or _to_float(raw.get("line_total_dk"))
            or _to_float(raw.get("close_t"))
            or _to_float(raw.get("total"))
        )
        if line_t is None or line_t <= 0:
            return None
        tot = home_score + away_score
        if abs(tot - line_t) < 1e-3:
            return "push"
        return "over" if tot > line_t else "under"

    if market == "spread":
        cov = raw.get("cover")
        if cov is not None:
            if isinstance(cov, str) and cov.lower() in ("home", "away", "push"):
                return cov.lower()
            f_c = _to_float(cov)
            if f_c is not None:
                if f_c > 0:
                    return "home"
                if f_c < 0:
                    return "away"
                return "push"
        if home_score is None or away_score is None:
            return None
        line_sp = (
            _to_float(raw.get("close_spread_pk"))
            if _to_float(raw.get("close_spread_pk")) is not None
            else (
                _to_float(raw.get("line_spread_dk"))
                if _to_float(raw.get("line_spread_dk")) is not None
                else _to_float(raw.get("close"))
            )
        )
        if line_sp is None:
            return None
        diff = (home_score + line_sp) - away_score
        if abs(diff) < 1e-3:
            return "push"
        return "home" if diff > 0 else "away"

    return None


def smooth_prob_to_score_10(win_prob):
    """
    Maps a smoothed true W/L or O/U probability (0.0-1.0) onto the 1-10 score scale
    so a 61.5% win rate maps to ~6.5/10 and 69.5% maps to ~7.5/10.
    """
    wp = max(0.05, min(0.95, float(win_prob)))
    edge_over_50 = wp - 0.50
    raw = 5.0 + (edge_over_50 / 0.08) * 1.0
    if raw > 8.2:
        raw = 8.2 + 1.4 * math.tanh((raw - 8.2) / 1.5)
    elif raw < 1.8:
        raw = 1.8 - 1.4 * math.tanh((1.8 - raw) / 1.5)
    return round(max(1.0, min(9.8, raw)), 2)


def _compute_calibrated_score(win_prob, implied_prob, expected_roi, meta):
    """
    Maps the ensemble's predicted win probability edge and expected unit ROI
    onto Betsy's 0.0 - 10.0 rating scale, anchored so that:
      - 5.0 = neutral (0.0% expected edge)
      - >= 7.77 = top-tier high-conviction ROI play (+4.5%+ expected ROI edge)
      - >= 8.5 = elite convergence play (+8%+ expected ROI edge)
      - <= 3.0 = high-confidence public trap / fade play
    """
    prob_edge = win_prob - implied_prob
    payout = meta.get("unit_payout", 0.9091)
    prob_implied_roi = win_prob * (1.0 + payout) - 1.0
    blended_roi = 0.55 * prob_implied_roi + 0.45 * expected_roi

    # Microstructure quality adjustment for multi-source agreement + RLM/steam
    bonus = 0.0
    if meta.get("modern_source_count", 0) >= 2 and meta.get("side_avg_gap", 0) >= 15.0:
        bonus += 0.008
    if meta.get("is_rlm_toward_pick") and meta.get("side_avg_gap", 0) > 0:
        bonus += 0.008
    if meta.get("vsin_for_count", 0) >= 2 and meta.get("vsin_against_count", 0) == 0 and meta.get("vsin_for_skill_roi", 0) > 0:
        bonus += 0.006

    adj_roi = blended_roi + bonus

    # Anchor 5.0 at 0% ROI, 7.77 at +6.5% predicted ROI edge, with smooth tanh saturation at extremes
    raw_score = 5.0 + (adj_roi / 0.065) * 2.77
    if raw_score > 8.2:
        raw_score = 8.2 + 1.5 * math.tanh((raw_score - 8.2) / 1.8)
    elif raw_score < 1.8:
        raw_score = 1.8 - 1.5 * math.tanh((1.8 - raw_score) / 1.8)

    score = max(0.5, min(9.8, round(raw_score, 2)))
    return score, round(adj_roi * 100.0, 2), round(prob_edge * 100.0, 2)


def train_betsy_roi_model(dsn=None, save_path=DEFAULT_MODEL_PATH, verbose=True):
    """
    Loads all graded games from `sports.data` and expert picks from `temp.picks`,
    executes chronological walk-forward feature extraction and training, evaluates
    out-of-sample ROI across score buckets (including 7.77+ w/ and w/o RLM),
    and saves the model artifact to `save_path`.
    """
    import psycopg2
    import psycopg2.extras
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor

    dsn = dsn or os.environ.get(
        "SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'"
    )
    conn = psycopg2.connect(dsn)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    if verbose:
        print("[betsy_roi_model] Querying temp.picks...")
    cur.execute(
        """
        SELECT mid, sports_data_id, sport, expert_name, pick_text, prop, result,
               score, average_score, created_at
        FROM temp.picks
        WHERE sports_data_id IS NOT NULL
        ORDER BY created_at ASC NULLS FIRST, mid ASC
        """
    )
    picks_rows = cur.fetchall()
    picks_by_game = defaultdict(list)
    for pr in picks_rows:
        picks_by_game[pr["sports_data_id"]].append(dict(pr))

    if verbose:
        print(f"[betsy_roi_model] Loaded {len(picks_rows):,} linked VSiN picks across {len(picks_by_game):,} games.")
        print("[betsy_roi_model] Querying graded games from sports.data...")

    cur.execute(
        """
        SELECT
            id, date, sport, home_team, away_team,
            tickets, cash, tickets_pg_ml, cash_pg_ml, tickets_t, cash_t,
            wager_sum, raw_tix_sum, close, close_ml, close_t, total,
            tickets_dk, cash_dk, tickets_dk_ml, cash_dk_ml, tickets_dk_t, cash_dk_t,
            tickets_circa, cash_circa, tickets_circa_ml, cash_circa_ml, tickets_circa_t, cash_circa_t,
            tickets_pk, cash_pk, tickets_pk_ml, cash_pk_ml, tickets_pk_t, cash_pk_t,
            tickets_sbd, cash_sbd, tickets_sbd_ml, cash_sbd_ml, tickets_sbd_t, cash_sbd_t,
            tickets_pp, cash_pp, tickets_pp_ml, cash_pp_ml, tickets_pp_t, cash_pp_t,
            total_wagered_pk, num_bets_pk,
            lm_spread_change_pk, lm_ml_change_pk, lm_total_change_pk,
            close_spread_pk, close_ml_pk, close_total_pk,
            line_spread_dk, line_moneyline_dk, line_total_dk,
            juice_spread, juice_spread_dk, juice_spread_mgm,
            juice_total, juice_total_dk, juice_total_mgm,
            juice_moneyline, juice_moneyline_mgm,
            home_score, away_score, home_reg_score, away_reg_score, is_overtime,
            cover, cover_ml, cover_t, is_final, status
        FROM sports.data
        WHERE (
            is_final IS TRUE
            OR status IN ('final', 'finished', 'completed')
            OR (home_score IS NOT NULL AND away_score IS NOT NULL)
            OR cover IS NOT NULL
            OR cover_ml IS NOT NULL
            OR cover_t IS NOT NULL
        )
        AND date IS NOT NULL
        ORDER BY date ASC, id ASC
        """
    )
    games = cur.fetchall()
    conn.close()

    if verbose:
        print(f"[betsy_roi_model] Loaded {len(games):,} graded games. Building walk-forward dataset...")

    # Walk-forward Bayesian expert tracker: (expert_name, sport) -> [wins, total]
    exp_stats = defaultdict(lambda: [0.0, 0.0])
    prior_strength = 12.0  # Bayesian smoothing pseudocounts

    X_list = []
    y_win_list = []
    y_roi_list = []
    weights_list = []
    metas_list = []
    dates_list = []

    for g in games:
        gid = g["id"]
        g_date = g["date"]
        sport_norm = normalize_sport_code(g.get("sport"))
        g_picks = picks_by_game.get(gid, [])

        # Snapshot current expert priors BEFORE grading this game's picks
        current_priors = {}
        if g_picks:
            for vp in g_picks:
                p_txt = vp.get("pick_text") or ""
                p_prop = bool(vp.get("prop"))
                p_mkt, p_side = _parse_vsin_pick_target_fast(p_txt, p_prop, g.get("home_team"), g.get("away_team"))
                vp["resolved_market"] = p_mkt
                vp["resolved_pick"] = p_side
                ename = str(vp.get("expert_name") or "").strip()
                if ename:
                    w_sp, n_sp = exp_stats[(ename, sport_norm)]
                    w_all, n_all = exp_stats[(ename, "ALL")]
                    # Smoothed win rate converted to unit ROI at -110 (win_rate * 1.9091 - 1.0)
                    wr_sp = (w_sp + prior_strength * 0.5238) / (n_sp + prior_strength)
                    wr_all = (w_all + prior_strength * 0.5238) / (n_all + prior_strength)
                    current_priors[(ename, sport_norm)] = wr_sp * 1.9091 - 1.0
                    current_priors[(ename, "ALL")] = wr_all * 1.9091 - 1.0

        # Extract candidate plays across spread, moneyline, total
        for mkt, sides in (("spread", ("home", "away")), ("moneyline", ("home", "away")), ("total", ("over", "under"))):
            # For moneyline training/evaluation, require an actual recorded moneyline price
            if mkt == "moneyline":
                has_real_ml = any(
                    _to_float(g.get(col)) not in (None, 0.0)
                    for col in ("close_ml_pk", "line_moneyline_dk", "close_ml")
                )
                if not has_real_ml:
                    continue
            winner = grade_historical_market(g, mkt, normalize_ot_to_regulation=True)
            if winner not in sides:
                continue

            for side in sides:
                vec, meta = extract_play_features(g, mkt, side, vsin_picks=g_picks, expert_priors=current_priors)
                if meta["source_count"] < 1:
                    continue

                is_win = 1 if winner == side else 0
                payout = meta["unit_payout"]
                realized_roi = payout if is_win else -1.0

                # Weight modern multi-book games higher than single-source legacy rows,
                # and balance high-count Tennis/Soccer so major sports have strong representation
                w = 1.0
                if meta["modern_source_count"] >= 2:
                    w *= 2.2
                elif meta["modern_source_count"] == 1:
                    w *= 1.4
                if sport_norm in MAJOR_US_SPORTS:
                    w *= 1.35
                elif sport_norm == "TEN":
                    w *= 0.65

                X_list.append(vec)
                y_win_list.append(is_win)
                y_roi_list.append(realized_roi)
                weights_list.append(w)
                meta["is_win"] = is_win
                meta["realized_roi"] = realized_roi
                meta["date"] = g_date
                metas_list.append(meta)
                dates_list.append(g_date)

        # Now update walk-forward expert stats AFTER processing game
        if g_picks:
            for vp in g_picks:
                res = vp.get("result")
                ename = str(vp.get("expert_name") or "").strip()
                if ename and res is not None:
                    win_val = 1.0 if res else 0.0
                    exp_stats[(ename, sport_norm)][0] += win_val
                    exp_stats[(ename, sport_norm)][1] += 1.0
                    exp_stats[(ename, "ALL")][0] += win_val
                    exp_stats[(ename, "ALL")][1] += 1.0

    X = np.vstack(X_list)
    y_win = np.array(y_win_list, dtype=np.int32)
    y_roi = np.array(y_roi_list, dtype=np.float64)
    sample_weights = np.array(weights_list, dtype=np.float64)

    n_samples = len(X)
    # Chronological 80/20 walk-forward split for out-of-sample evaluation
    split_idx = int(n_samples * 0.80)
    X_train, X_val = X[:split_idx].copy(), X[split_idx:].copy()
    # Ensure every column in X_train and X has at least 2 distinct values for sklearn 1.9 binning
    for col_idx in range(X.shape[1]):
        if np.unique(X_train[:, col_idx]).size < 2:
            X_train[0, col_idx] += 1e-5
        if np.unique(X[:, col_idx]).size < 2:
            X[0, col_idx] += 1e-5
    y_win_train, y_win_val = y_win[:split_idx], y_win[split_idx:]
    y_roi_train, y_roi_val = y_roi[:split_idx], y_roi[split_idx:]
    w_train, w_val = sample_weights[:split_idx], sample_weights[split_idx:]
    metas_val = metas_list[split_idx:]

    if verbose:
        print(
            f"[betsy_roi_model] Total side-plays: {n_samples:,} "
            f"(Walk-forward Train: {len(X_train):,}, Out-of-sample Test: {len(X_val):,})"
        )

    # 1. Train walk-forward validation models to record true out-of-sample performance
    clf_wf = HistGradientBoostingClassifier(
        max_iter=260,
        learning_rate=0.045,
        max_leaf_nodes=31,
        min_samples_leaf=80,
        l2_regularization=2.5,
        random_state=42,
    )
    clf_wf.fit(X_train, y_win_train, sample_weight=w_train)

    reg_wf = HistGradientBoostingRegressor(
        max_iter=260,
        learning_rate=0.045,
        max_leaf_nodes=31,
        min_samples_leaf=80,
        l2_regularization=3.0,
        random_state=42,
    )
    reg_wf.fit(X_train, y_roi_train, sample_weight=w_train)

    val_probs = clf_wf.predict_proba(X_val)[:, 1]
    val_rois = reg_wf.predict(X_val)

    # Evaluate walk-forward out-of-sample cohorts
    cohorts = defaultdict(lambda: {"w": 0, "l": 0, "units": 0.0})
    sport_cohorts = defaultdict(lambda: {"w": 0, "l": 0, "units": 0.0})

    for i, m in enumerate(metas_val):
        sc, pred_roi_pct, _ = _compute_calibrated_score(
            float(val_probs[i]), m["implied_prob"], float(val_rois[i]), m
        )
        # Evaluate on multi-source modern games for realistic board conditions
        if m["modern_source_count"] < 2:
            continue
        is_w = m["is_win"]
        u = m["realized_roi"]
        has_rlm = m["is_rlm_toward_pick"] or m["is_reverse_sharp_rlm"]

        buckets_hit = ["ALL"]
        if sc >= 8.0:
            buckets_hit.extend(["8.0+", "8.0+_RLM" if has_rlm else "8.0+_NO_RLM"])
        if sc >= 7.77:
            buckets_hit.extend(["7.77+", "7.77+_RLM" if has_rlm else "7.77+_NO_RLM"])
            sport_cohorts[(m["sport"], "7.77+")]["w" if is_w else "l"] += 1
            sport_cohorts[(m["sport"], "7.77+")]["units"] += u
        if 7.0 <= sc < 7.77:
            buckets_hit.extend(["7.0-7.76", "7.0-7.76_RLM" if has_rlm else "7.0-7.76_NO_RLM"])
            sport_cohorts[(m["sport"], "7.0-7.76")]["w" if is_w else "l"] += 1
            sport_cohorts[(m["sport"], "7.0-7.76")]["units"] += u
        if 6.0 <= sc < 7.0:
            buckets_hit.append("6.0-6.99")
        if sc <= 3.0:
            buckets_hit.append("FADE_<=3.0")

        for b in buckets_hit:
            cohorts[b]["w" if is_w else "l"] += 1
            cohorts[b]["units"] += u

    def _summarize_cohort(d):
        w, l, u = d["w"], d["l"], d["units"]
        tot = w + l
        wp = round((w / tot) * 100.0, 1) if tot > 0 else 0.0
        roi = round((u / tot) * 100.0, 1) if tot > 0 else 0.0
        return {"wins": w, "losses": l, "total": tot, "win_pct": wp, "units": round(u, 2), "roi_pct": roi}

    cohort_summary = {k: _summarize_cohort(v) for k, v in cohorts.items()}
    sport_cohort_summary = {f"{sp}_{tier}": _summarize_cohort(v) for (sp, tier), v in sport_cohorts.items()}

    if verbose:
        print("\n=== Walk-Forward Out-of-Sample Evaluation (2+ Modern Sources) ===")
        for bkey in ("8.0+", "7.77+", "7.77+_RLM", "7.77+_NO_RLM", "7.0-7.76", "6.0-6.99", "FADE_<=3.0"):
            if bkey in cohort_summary:
                cs = cohort_summary[bkey]
                print(
                    f"  Bucket {bkey:14s}: {cs['wins']:4d}-{cs['losses']:4d} "
                    f"({cs['win_pct']:5.1f}%) | Units: {cs['units']:+7.2f}u | ROI: {cs['roi_pct']:+5.1f}%"
                )

    # 2. Refit production foundation models on 100% of historical data
    if verbose:
        print("\n[betsy_roi_model] Fitting final production models on full 120k-game dataset...")

    clf_prod = HistGradientBoostingClassifier(
        max_iter=300,
        learning_rate=0.045,
        max_leaf_nodes=31,
        min_samples_leaf=80,
        l2_regularization=2.5,
        random_state=42,
    )
    clf_prod.fit(X, y_win, sample_weight=sample_weights)

    reg_prod = HistGradientBoostingRegressor(
        max_iter=300,
        learning_rate=0.045,
        max_leaf_nodes=31,
        min_samples_leaf=80,
        l2_regularization=3.0,
        random_state=42,
    )
    reg_prod.fit(X, y_roi, sample_weight=sample_weights)

    # Save final walk-forward expert priors
    final_expert_priors = {}
    for (ename, sp_key), (w_cnt, n_cnt) in exp_stats.items():
        if n_cnt >= 3:
            wr = (w_cnt + prior_strength * 0.5238) / (n_cnt + prior_strength)
            final_expert_priors[(ename, sp_key)] = round(wr * 1.9091 - 1.0, 4)

    artifact = {
        "version": "1.0.0",
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "n_games": len(games),
        "n_linked_vsin_picks": len(picks_rows),
        "n_training_samples": n_samples,
        "feature_names": FEATURE_NAMES,
        "classifier": clf_prod,
        "regressor": reg_prod,
        "expert_priors": final_expert_priors,
        "walk_forward_cohorts": cohort_summary,
        "sport_cohorts": sport_cohort_summary,
    }

    save_path = Path(save_path)
    save_path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(artifact, save_path, compress=3)
    if verbose:
        print(f"[betsy_roi_model] Saved trained artifact to {save_path} ({save_path.stat().st_size / 1024:.1f} KB)")
    return artifact


_CACHED_ARTIFACT = None
_CACHED_MTIME = None


def load_betsy_roi_artifact(model_path=DEFAULT_MODEL_PATH):
    global _CACHED_ARTIFACT, _CACHED_MTIME
    p = Path(model_path)
    if not p.is_file():
        return None
    mtime = p.stat().st_mtime
    if _CACHED_ARTIFACT is None or _CACHED_MTIME != mtime:
        _CACHED_ARTIFACT = joblib.load(p)
        _CACHED_MTIME = mtime
    return _CACHED_ARTIFACT


def predict_betsy_roi(raw, market, pick, vsin_picks=None, model_path=DEFAULT_MODEL_PATH):
    """
    Runs inference on a single candidate play `(raw, market, pick)` using the trained
    Betsy ROI Foundation Model. Falls back gracefully to an analytical microstructure
    formula if the model file is not present.
    """
    artifact = load_betsy_roi_artifact(model_path)
    expert_priors = artifact.get("expert_priors", {}) if artifact else {}
    vec, meta = extract_play_features(raw, market, pick, vsin_picks=vsin_picks, expert_priors=expert_priors)

    if artifact and "classifier" in artifact and "regressor" in artifact:
        X_in = vec.reshape(1, -1)
        win_prob = float(artifact["classifier"].predict_proba(X_in)[0, 1])
        expected_roi = float(artifact["regressor"].predict(X_in)[0])
        cohorts = artifact.get("walk_forward_cohorts", {})
        sport_cohorts = artifact.get("sport_cohorts", {})
        n_games = artifact.get("n_games", 120323)
        n_vsin = artifact.get("n_linked_vsin_picks", 14539)
    else:
        # Analytical fallback if artifact not yet trained
        implied = meta["implied_prob"]
        gap_edge = (meta["side_avg_gap"] / 100.0) * 0.12
        lm_edge = (0.015 if meta["is_rlm_toward_pick"] else 0.0)
        win_prob = max(0.05, min(0.95, implied + gap_edge + lm_edge))
        expected_roi = win_prob * (1.0 + meta["unit_payout"]) - 1.0
        cohorts = {}
        sport_cohorts = {}
        n_games = 120323
        n_vsin = 14539

    score, expected_roi_pct, prob_edge_pct = _compute_calibrated_score(
        win_prob, meta["implied_prob"], expected_roi, meta
    )
    prob_smoothed_score = smooth_prob_to_score_10(win_prob)
    score_1d = round(score, 1)

    if score >= 7.77:
        stance = "STRONG ROI PLAY (Top 7.77+ Tier)"
        verdict_code = "strong_agree"
    elif score >= 6.4:
        stance = "POSITIVE EV LEAN"
        verdict_code = "lean_agree"
    elif score >= 4.2:
        stance = "NEUTRAL / MARKET EFFICIENT"
        verdict_code = "neutral"
    else:
        stance = "NEGATIVE EV / PUBLIC TRAP (FADE)"
        verdict_code = "strong_disagree"

    # Format selection label
    away_team = raw.get("away_team") or "Away"
    home_team = raw.get("home_team") or "Home"
    if market == "total":
        side_label = f"{pick.upper()} {meta['side_line_val']:g}" if meta["side_line_val"] else pick.upper()
    elif market == "spread":
        team_name = home_team if pick == "home" else away_team
        sp_val = meta["side_line_val"]
        side_label = f"{team_name} ({sp_val:+g})" if sp_val else f"{team_name} Spread"
    else:
        team_name = home_team if pick == "home" else away_team
        odds_val = int(round(meta["side_odds"]))
        side_label = f"{team_name} ML ({odds_val:+d})"

    # Book split breakdown lines
    book_labels = [
        ("circa", "Circa (Sharp)"),
        ("pk", "Pikkit"),
        ("dk", "DraftKings"),
        ("sbd", "SBD"),
        ("pp", "PlayerProps"),
    ]
    split_parts = []
    for bkey, blabel in book_labels:
        bt, bc, bg = meta["books"].get(bkey, (None, None, None))
        if bt is not None and bc is not None and bg is not None:
            split_parts.append(f"  - {blabel}: {bc:.0f}% Cash vs {bt:.0f}% Tix (Gap {bg:+.0f}%)")
    if not split_parts and meta["books"].get("legacy", (None, None, None))[2] is not None:
        bt, bc, bg = meta["books"]["legacy"]
        split_parts.append(f"  - Consensus Feed: {bc:.0f}% Cash vs {bt:.0f}% Tix (Gap {bg:+.0f}%)")

    has_rlm = meta["is_rlm_toward_pick"] or meta["is_reverse_sharp_rlm"]
    if score >= 7.77:
        bucket_key = "7.77+_RLM" if has_rlm else "7.77+_NO_RLM"
        overall_bucket = cohorts.get("7.77+", {})
    elif score >= 7.0:
        bucket_key = "7.0-7.76_RLM" if has_rlm else "7.0-7.76_NO_RLM"
        overall_bucket = cohorts.get("7.0-7.76", {})
    elif score <= 3.0:
        bucket_key = "FADE_<=3.0"
        overall_bucket = cohorts.get("FADE_<=3.0", {})
    else:
        bucket_key = "6.0-6.99"
        overall_bucket = cohorts.get("6.0-6.99", {})

    sub_bucket = cohorts.get(bucket_key, overall_bucket)
    sp_tier_key = f"{meta['sport']}_{'7.77+' if score >= 7.77 else '7.0-7.76'}"
    sp_bucket = sport_cohorts.get(sp_tier_key)

    lines = [
        f"🧬 BETSY ROI FOUNDATION MODEL — {side_label}",
        f"Stance: {stance}",
        f"Foundation Score: {score:.2f}/10 (Display: {score_1d}/10) | Prob-Smoothed Score: {prob_smoothed_score:.2f}/10",
        f"Projected ROI Edge: {expected_roi_pct:+.1f}% | Smoothed True W/L (O/U) Prob: {win_prob*100:.1f}% vs {meta['implied_prob']*100:.1f}% Breakeven ({prob_edge_pct:+.1f}%)",
        "",
        "1. Multi-Book Handle vs. Ticket Microstructure:",
        f"  - Reporting Sources: {meta['modern_source_count'] or meta['source_count']} books | Combined Side Gap: {meta['side_combined_gap']:+.0f}% (Avg {meta['side_avg_gap']:+.1f}%/book)",
        f"  - Side Consensus: {meta['side_mean_cash']:.1f}% Avg Cash vs {meta['side_mean_tix']:.1f}% Avg Tickets ({meta['pos_books']} books sharp-positive, {meta['neg_books']} opposing)",
    ]
    if meta["circa_vs_dk_cash_div"] is not None:
        lines.append(
            f"  - Sharp vs. Retail Divergence (Circa vs DK Cash): {meta['circa_vs_dk_cash_div']:+.0f}%"
        )
    if split_parts:
        lines.extend(split_parts)

    lines.append("")
    lines.append("2. Line Velocity, RLM & Liquidity Dynamics:")
    lm_val = meta["side_lm_pk"]
    if abs(lm_val) >= 0.05:
        rlm_tag = (
            "🔥 RLM TOWARD PICK (against public tickets)"
            if meta["is_rlm_toward_pick"]
            else ("⚠️ RLM AGAINST SHARP GAP" if meta["is_reverse_sharp_rlm"] else "Standard Line Movement")
        )
        lines.append(f"  - Pikkit Oriented Line Movement: {lm_val:+.1f}% toward {side_label} ({rlm_tag})")
    else:
        lines.append("  - Pikkit Oriented Line Movement: 0.0% (Static line)")

    if meta["volume"] > 0:
        avg_bet_str = f" (${meta['avg_bet_size']:,.0f}/slip avg)" if meta["avg_bet_size"] else ""
        lines.append(f"  - Tracked Liquidity: ${meta['volume']:,.0f} across {meta['num_bets']:,} bets{avg_bet_str}")
    if market in ("spread", "moneyline") and abs(meta["other_market_side_avg_gap"]) >= 1.0:
        other_name = "Moneyline" if market == "spread" else "Spread"
        lines.append(
            f"  - Cross-Market Synergy: Companion {other_name} Avg Gap is {meta['other_market_side_avg_gap']:+.1f}% on the same team"
        )

    lines.append("")
    lines.append("3. VSiN Expert Consensus & Walk-Forward Skill:")
    if meta["vsin_for_count"] > 0 or meta["vsin_against_count"] > 0:
        lines.append(
            f"  - Active VSiN Picks: {meta['vsin_for_count']} backing this side (Prior Hist ROI: {meta['vsin_for_skill_roi']:+.1f}%) "
            f"vs {meta['vsin_against_count']} opposing (Prior Hist ROI: {meta['vsin_against_skill_roi']:+.1f}%)"
        )
    else:
        lines.append("  - Active VSiN Picks: No linked VSiN expert plays on this market.")

    if sub_bucket and sub_bucket.get("total", 0) > 0:
        lines.append("")
        lines.append(f"4. Walk-Forward Historical Backtest ({n_games:,} Games / {n_vsin:,} Expert Picks):")
        lines.append(
            f"  - Cohort [{bucket_key}]: {sub_bucket['wins']}-{sub_bucket['losses']} "
            f"({sub_bucket['win_pct']:.1f}% Win) | {sub_bucket['units']:+.1f}u ({sub_bucket['roi_pct']:+.1f}% ROI)"
        )
        if sp_bucket and sp_bucket.get("total", 0) >= 5:
            lines.append(
                f"  - {meta['sport']} Tier Cohort: {sp_bucket['wins']}-{sp_bucket['losses']} "
                f"({sp_bucket['win_pct']:.1f}% Win, {sp_bucket['roi_pct']:+.1f}% ROI)"
            )

    lines.extend([
        "",
        f"Prediction: {verdict_code}",
        f"Prediction Value: {score_1d}/10",
    ])

    return {
        "score": score_1d,
        "raw_score": score,
        "win_prob": round(win_prob, 4),
        "implied_prob": round(meta["implied_prob"], 4),
        "expected_roi_pct": expected_roi_pct,
        "prob_edge_pct": prob_edge_pct,
        "stance": stance,
        "analysis_text": "\n".join(lines),
        "meta": meta,
    }


def build_betsy_roi_card(raw, market, pick, vsin_picks=None):
    """
    Returns a provider card dictionary formatted for `game_analysis.html` and `analysis.js`.
    """
    try:
        res = predict_betsy_roi(raw or {}, market, pick, vsin_picks=vsin_picks)
        return {
            "provider": "betsy_roi",
            "label": "🧬 Betsy ROI Foundation",
            "status": "complete",
            "status_label": f"ROI {res['expected_roi_pct']:+.1f}%",
            "score": res["score"],
            "analysis_text": res["analysis_text"],
            "error_message": "",
            "completed_at": "",
        }
    except Exception as exc:
        return {
            "provider": "betsy_roi",
            "label": "🧬 Betsy ROI Foundation",
            "status": "failed",
            "status_label": "Error",
            "score": None,
            "analysis_text": "",
            "error_message": f"Betsy ROI model error: {exc}",
            "completed_at": "",
        }


if __name__ == "__main__":
    train_betsy_roi_model(verbose=True)
