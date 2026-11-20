#!/usr/bin/env python3
"""
fundamental_knn_helper.py
=========================
Generates splits-free, fundamental + blinded-KNN context for Betsy's LLM handicappers
(OpenAI, Gemini, GPT-OSS 120B, Claude), while leaving the Betsy Foundation ROI Model
(`betsy_roi_model.py`) and legacy `splits_helper.py` untouched.

Why:
Passing raw betting splits (ticket %, cash %, handle gaps, RLM) into the LLM prompt
causes confirmation bias and double-counting with Betsy's decision trees and foundation
ROI model. Instead, this module provides:
1. Clean, splits-free matchup context (teams, start time, spread/total/ML lines,
   implied team totals, and SICScore injury/health grades if available — NO ticket/cash splits).
2. Subjective/Fundamental Factor Extraction & Team-Name Blinding:
   Blinds historical and current handicap text to team names (`[HOME_TEAM]`, `[AWAY_TEAM]`)
   and extracts the qualitative external factors surrounding the contest:
   - Positive Cover-Margin Drivers (`r > 0` from `self_analysis_cover_margin_handicap.md`):
     * `run_defense_mismatch` (+2.88 pts overall; +8.40 pts CFB)
     * `secondary_cb_injury` (+2.23 pts overall; +3.56 pts CFB)
     * `pace_tempo_mismatch` (+1.32 pts)
     * `revenge_former_team` (+1.15 pts)
     * `ex_player_inside_info` (former player/coach/matchup inside knowledge)
   - Negative-EV Narrative Traps (`r < 0` / Fade Drivers):
     * `lookahead_sandwich_spot` (-3.94 pts, 36.0% win, p=0.026)
     * `backup_qb_goalie_bullpen` (-2.44 pts, 46.2% win)
     * `red_zone_regression` (-1.49 pts, 46.8% win, p=0.0056)
     * `weather_conditions` (-0.83 pts overall; -3.81 pts NFL)
     * `rest_advantage` (-0.58 pts, 42.0% win — already priced into opener)
3. Blinded Historical KNN with Doubled Search Radius (Flipping Home/Road & Spread):
   Matches the closest historical contests in `sports.data` + `temp.picks` and doubles
   the candidate pool by flipping Home and Road (`spread -> -spread`, `cover_margin -> -cover_margin`,
   `[HOME_TEAM] <-> [AWAY_TEAM]`).
4. SME Default Weights & Blinded Calibration Experiment (`--run-blinding-experiment`):
   Evaluates similarity using a weighted distance metric (`knn_weights.json`) that can be
   set by human SMEs or calibrated via a leave-one-out blinding experiment with zero team
   or market-split leakage.
"""

import argparse
import datetime
import json
import math
import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import psycopg2
from psycopg2.extras import RealDictCursor

REPO_DIR = Path(__file__).resolve().parent
KNN_WEIGHTS_PATH = REPO_DIR / "knn_weights.json"
KNN_CACHE_PATH = REPO_DIR / "data" / "blinded_knn_index.json"
KNN_CACHE_TTL_SECONDS = 6 * 3600  # 6 hours

DEFAULT_DB_DSN = os.environ.get(
    "SPORTS_DB_DSN",
    "dbname='sports' user='postgres' host='localhost' port='5432'",
)

# SME Default Weights calibrated from empirical cover-margin correlations
DEFAULT_SME_WEIGHTS: Dict[str, float] = {
    "run_defense_mismatch": 2.50,
    "secondary_cb_injury": 2.20,
    "pace_tempo_mismatch": 1.35,
    "ex_player_inside_info": 1.30,
    "revenge_former_team": 1.15,
    "lookahead_sandwich_spot": 1.80,
    "backup_qb_goalie_bullpen": 1.50,
    "red_zone_regression": 1.45,
    "weather_conditions": 1.10,
    "rest_advantage": 1.00,
    "spread_proximity": 1.60,
    "total_proximity": 0.80,
    "blinded_text_cosine": 2.00,
}

# Qualitative / Subjective Factor Keyword Patterns
FACTOR_PATTERNS: Dict[str, List[str]] = {
    "run_defense_mismatch": [
        r"\brun\s+defense\b",
        r"\brush(?:ing)?\s+defense\b",
        r"\bground\s+(?:game|attack|dominance|edge|mismatch)\b",
        r"\byards\s+per\s+carry\b",
        r"\bypc\b",
        r"\bfront\s+seven\b",
        r"\bd-line\b",
        r"\bdefensive\s+front\b",
        r"\bstop(?:ping)?\s+the\s+run\b",
        r"\boffensive\s+line\s+(?:push|dominance|edge|advantage)\b",
    ],
    "secondary_cb_injury": [
        r"\bsecondary\b",
        r"\bcornerback\b",
        r"\bcb\d?\b",
        r"\bpass\s+defense\b",
        r"\bdb\s+(?:out|injur|cluster|depleted)\b",
        r"\bsafety\s+(?:out|injur)\b",
        r"\bcoverage\s+mismatch\b",
        r"\bstarting\s+corners?\b",
        r"\bbackup\s+(?:cb|corner|secondary)\b",
    ],
    "pace_tempo_mismatch": [
        r"\bpace\b",
        r"\btempo\b",
        r"\bpossessions?\b",
        r"\btransition\b",
        r"\bup-tempo\b",
        r"\bfast-paced\b",
        r"\bslow\s+down\b",
        r"\bclock\s+control\b",
        r"\bseconds\s+per\s+play\b",
    ],
    "revenge_former_team": [
        r"\brevenge\b",
        r"\bavenge\b",
        r"\bformer\s+team\b",
        r"\bloops?\s+back\b",
        r"\bblowout\s+loss\s+earlier\b",
        r"\brematch\b",
        r"\bpayback\b",
    ],
    "ex_player_inside_info": [
        r"\bformer\s+(?:player|starter|quarterback|guard|center|winger|goalie|pitcher|teammate|coordinator|assistant)\b",
        r"\bex-(?:player|teammate|coach|starter)\b",
        r"\btransfer(?:red)?\s+from\b",
        r"\binside\s+(?:info|knowledge|familiarity)\b",
        r"\bknows\s+the\s+(?:system|playbook|scheme|roster|tendencies)\b",
        r"\bplayed\s+(?:for|against)\s+them\b",
        r"\bhead-to-head\s+familiarity\b",
    ],
    "lookahead_sandwich_spot": [
        r"\blookahead\b",
        r"\blook-ahead\b",
        r"\bletdown\b",
        r"\blet-down\b",
        r"\bsandwich\s+spot\b",
        r"\btrap\s+game\b",
        r"\bsleepwalk\b",
        r"\bflat\s+spot\b",
    ],
    "backup_qb_goalie_bullpen": [
        r"\bbackup\s+(?:qb|quarterback|goalie|goaltender|netminder)\b",
        r"\bsecond-string\b",
        r"\bthird-string\b",
        r"\bbullpen\s+(?:game|mismatch|taxed|depleted)\b",
        r"\bspot\s+starter\b",
    ],
    "red_zone_regression": [
        r"\bred\s*zone\b",
        r"\bgoal-line\b",
        r"\btd\s*%\b",
        r"\btouchdown\s+(?:efficiency|percentage|regression)\b",
        r"\bfinishing\s+drives\b",
    ],
    "weather_conditions": [
        r"\bweather\b",
        r"\bwind(?:s|y)?\b",
        r"\brain(?:ing|y)?\b",
        r"\bsnow(?:ing)?\b",
        r"\btemperature\b",
        r"\bfreezing\b",
        r"\bmph\b",
        r"\bprecipitation\b",
    ],
    "rest_advantage": [
        r"\brest\s+advantage\b",
        r"\bbye\s+week\b",
        r"\bback-to-back\b",
        r"\bb2b\b",
        r"\b3-in-4\b",
        r"\b4-in-6\b",
        r"\bshort\s+week\b",
        r"\bextra\s+(?:days?\s+of\s+)?rest\b",
        r"\btravel\s+fatigue\b",
    ],
}

STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "have", "has", "had",
    "are", "was", "were", "will", "would", "should", "could", "their", "there",
    "they", "them", "into", "over", "under", "game", "play", "pick", "team",
    "home", "away", "road", "score", "final", "line", "spread", "total", "odds",
    "points", "goals", "runs", "matchup", "versus", "against", "while", "where",
    "when", "which", "also", "more", "most", "very", "just", "only", "been",
    # Explicitly strip market-split terms so historical text similarity is 100% splits-free
    "tickets", "cash", "handle", "splits", "circa", "draftkings", "pikkit",
    "betmgm", "public", "sharp", "rlm", "steam", "whale", "wagered", "bets",
}


def load_knn_weights() -> Dict[str, float]:
    """Loads SME or blinding-experiment calibrated weights from `knn_weights.json`."""
    weights = dict(DEFAULT_SME_WEIGHTS)
    if KNN_WEIGHTS_PATH.is_file():
        try:
            loaded = json.loads(KNN_WEIGHTS_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                src = loaded.get("weights", loaded)
                for k, v in src.items():
                    if k in weights and isinstance(v, (int, float)):
                        weights[k] = float(v)
        except Exception:
            pass
    else:
        try:
            KNN_WEIGHTS_PATH.write_text(
                json.dumps(
                    {
                        "source": "SME_DEFAULT_COVER_MARGIN_CALIBRATION",
                        "updated_at": datetime.datetime.now().isoformat(),
                        "weights": weights,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass
    return weights


def _team_tokens(team_name: str) -> List[str]:
    if not team_name:
        return []
    cleaned = re.sub(r"[^A-Za-z0-9\s]", " ", team_name).strip()
    parts = [p for p in cleaned.split() if len(p) >= 3]
    out = [team_name.strip()]
    if len(parts) >= 2:
        out.append(" ".join(parts[:-1]))
        out.append(parts[-1])
    out.extend(parts)
    # Deduplicate longest first
    seen = set()
    uniq = []
    for p in sorted(out, key=len, reverse=True):
        pl = p.lower()
        if pl not in seen and pl not in ("state", "city", "tech", "north", "south", "east", "west", "central"):
            seen.add(pl)
            uniq.append(p)
    return uniq


def blind_handicap_text(text: str, home_team: str = "", away_team: str = "") -> str:
    """
    Blinds a handicap text to specific team names, replacing references to the
    home team with `[HOME_TEAM]` and the away team with `[AWAY_TEAM]`, and strips
    any raw betting split / ticket / cash lines so similarity reflects only
    fundamental & situational handicapping angles.
    """
    if not text:
        return ""

    # Remove lines that are purely betting split dumps or final score lines
    filtered_lines = []
    for line in text.splitlines():
        l_low = line.lower()
        if any(
            tok in l_low
            for tok in (
                "tickets_dk",
                "cash_dk",
                "tickets_circa",
                "cash_circa",
                "% of tickets",
                "% of cash",
                "ticket/cash",
                "final_score:",
                "bet_classification:",
            )
        ):
            continue
        filtered_lines.append(line)

    out = "\n".join(filtered_lines)

    for tok in _team_tokens(home_team):
        out = re.sub(r"\b" + re.escape(tok) + r"\b", "[HOME_TEAM]", out, flags=re.IGNORECASE)
    for tok in _team_tokens(away_team):
        out = re.sub(r"\b" + re.escape(tok) + r"\b", "[AWAY_TEAM]", out, flags=re.IGNORECASE)

    return out.strip()


def flip_blinded_text_orientation(blinded_text: str) -> str:
    """Swaps `[HOME_TEAM]` and `[AWAY_TEAM]` when flipping Home and Road orientation."""
    if not blinded_text:
        return ""
    tmp = blinded_text.replace("[HOME_TEAM]", "__TMP_HOME__")
    tmp = tmp.replace("[AWAY_TEAM]", "[HOME_TEAM]")
    return tmp.replace("__TMP_HOME__", "[AWAY_TEAM]")


def extract_subjective_factors(blinded_text: str) -> Dict[str, float]:
    """
    Extracts a subjective/fundamental factor vector from blinded handicap text.
    Returns values in [0.0, 1.0] indicating strength of presence of each factor.
    """
    vec: Dict[str, float] = {k: 0.0 for k in FACTOR_PATTERNS}
    if not blinded_text:
        return vec
    low = blinded_text.lower()
    for factor, patterns in FACTOR_PATTERNS.items():
        hits = 0
        for pat in patterns:
            if re.search(pat, low):
                hits += 1
        if hits > 0:
            vec[factor] = min(1.0, 0.65 + 0.20 * (hits - 1))
    return vec


def extract_blinded_tokens(blinded_text: str, top_n: int = 35) -> Dict[str, float]:
    """Extracts normalized term frequencies from team-blinded, splits-free text."""
    if not blinded_text:
        return {}
    words = re.findall(r"\[HOME_TEAM\]|\[AWAY_TEAM\]|[a-z]{4,}", blinded_text.lower())
    counts = Counter(w for w in words if w not in STOPWORDS)
    if not counts:
        return {}
    most = counts.most_common(top_n)
    norm = math.sqrt(sum(c * c for _, c in most)) or 1.0
    return {w: round(c / norm, 4) for w, c in most}


def cosine_sim_sparse(a: Dict[str, float], b: Dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    common = set(a.keys()) & set(b.keys())
    if not common:
        return 0.0
    return max(0.0, min(1.0, sum(a[k] * b[k] for k in common)))


def build_or_load_historical_knn_index(force_rebuild: bool = False) -> List[Dict[str, Any]]:
    """
    Loads or builds the cached historical blinded contest index from `sports.data`
    joined with `temp.picks`. Each historical contest with a graded outcome and
    handicap text is stored with its blinded text, extracted subjective factors,
    spread, total, cover margin, and historical model scores.
    """
    if not force_rebuild and KNN_CACHE_PATH.is_file():
        try:
            age = time.time() - KNN_CACHE_PATH.stat().st_mtime
            if age < KNN_CACHE_TTL_SECONDS:
                data = json.loads(KNN_CACHE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, list) and data:
                    return data
        except Exception:
            pass

    records: List[Dict[str, Any]] = []
    try:
        conn = psycopg2.connect(DEFAULT_DB_DSN)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT
                    d.id AS game_id,
                    d.sport,
                    d.date,
                    d.home_team,
                    d.away_team,
                    d.home_score,
                    d.away_score,
                    d.is_overtime,
                    d.home_reg_score,
                    d.away_reg_score,
                    COALESCE(d.line_spread_dk, d.close_spread_pk, d.close) AS spread_line,
                    COALESCE(d.line_total_dk, d.close_total_pk, d.close_t, d.total) AS total_line,
                    p.mid,
                    p.expert_name,
                    p.pick_text,
                    p.prop,
                    p.result,
                    p.average_score,
                    p.score_gemini,
                    p.score_openai,
                    p.score_claude,
                    p.score_gpt_oss,
                    COALESCE(
                        NULLIF(p.prediction_gemini_text, ''),
                        NULLIF(p.prediction_openai_text, ''),
                        NULLIF(p.prediction_claude_text, ''),
                        NULLIF(p.prediction_gpt_oss_text, ''),
                        NULLIF(p.ai_summary, '')
                    ) AS handicap_text
                FROM temp.picks p
                JOIN sports.data d ON p.sports_data_id = d.id
                WHERE d.home_score IS NOT NULL
                  AND d.away_score IS NOT NULL
                  AND COALESCE(p.prop, FALSE) = FALSE
                  AND (
                      p.prediction_gemini_text IS NOT NULL
                      OR p.prediction_openai_text IS NOT NULL
                      OR p.ai_summary IS NOT NULL
                  )
                ORDER BY d.date DESC
                LIMIT 1200
                """
            )
            rows = cur.fetchall()
        conn.close()
    except Exception as exc:
        print(f"[fundamental_knn] Warning querying historical index: {exc}")
        return []

    seen_games = set()
    for r in rows:
        gid = r["game_id"]
        raw_text = (r.get("handicap_text") or "").strip()
        if not raw_text or len(raw_text) < 40:
            continue
        # Keep up to 2 distinct pick perspectives per historical game
        key = (gid, (r.get("pick_text") or "")[:25])
        if key in seen_games:
            continue
        seen_games.add(key)

        try:
            home_sc = float(r["home_score"])
            away_sc = float(r["away_score"])
        except (TypeError, ValueError):
            continue

        spread_val = None
        if r.get("spread_line") is not None:
            try:
                spread_val = float(r["spread_line"])
            except (TypeError, ValueError):
                spread_val = None

        total_val = None
        if r.get("total_line") is not None:
            try:
                total_val = float(r["total_line"])
            except (TypeError, ValueError):
                total_val = None

        home_margin = home_sc - away_sc
        home_cover_margin = (home_margin + spread_val) if spread_val is not None else home_margin

        sport_up = (r.get("sport") or "").upper()
        home_reg = None
        away_reg = None
        if r.get("home_reg_score") is not None and r.get("away_reg_score") is not None:
            try:
                home_reg = float(r["home_reg_score"])
                away_reg = float(r["away_reg_score"])
            except (TypeError, ValueError):
                home_reg = None
                away_reg = None

        went_to_ot = bool(r.get("is_overtime"))
        if not went_to_ot and sport_up != "TEN" and home_reg is not None and away_reg is not None:
            if home_reg != home_sc or away_reg != away_sc:
                went_to_ot = True

        # Never include overtime games in KNN calibration/analog training unless normalized to regulation score
        if went_to_ot and (sport_up == "TEN" or home_reg is None or away_reg is None):
            continue

        reg_home_margin = (home_reg - away_reg) if (sport_up != "TEN" and home_reg is not None and away_reg is not None) else home_margin
        reg_home_cover_margin = (reg_home_margin + spread_val) if spread_val is not None else reg_home_margin

        # Check if Overtime flipped the Spread or Total outcome (e.g. Under winning in regulation, lost in OT)
        ot_flipped_outcome = False
        if went_to_ot:
            if spread_val is not None and (reg_home_cover_margin * home_cover_margin < 0):
                ot_flipped_outcome = True
            if total_val is not None and home_reg is not None and away_reg is not None:
                reg_tot = home_reg + away_reg
                fin_tot = home_sc + away_sc
                if (reg_tot - total_val) * (fin_tot - total_val) < 0:
                    ot_flipped_outcome = True

        in_game_injury_fluke = bool(
            re.search(
                r"\b(?:in-game\s+injury|exited\s+early|left\s+the\s+game|ejected\s+in\s+the\s+first|ruled\s+out\s+mid-game)\b",
                raw_text.lower(),
            )
        )

        if ot_flipped_outcome:
            process_reliability_weight = 0.20
            process_note = "⚠️ OT Flipped Result (Reg Score Used, 0.20x wt)"
        elif went_to_ot or in_game_injury_fluke:
            process_reliability_weight = 0.35
            process_note = "⚠️ OT/Injury Variance (0.35x wt)"
        else:
            process_reliability_weight = 1.00
            process_note = "Clean Regulation (1.0x wt)"

        blinded = blind_handicap_text(
            raw_text,
            home_team=r.get("home_team") or "",
            away_team=r.get("away_team") or "",
        )
        blinded_pick = blind_handicap_text(
            r.get("pick_text") or "",
            home_team=r.get("home_team") or "",
            away_team=r.get("away_team") or "",
        )
        factors = extract_subjective_factors(blinded)
        tokens = extract_blinded_tokens(blinded)

        # Short 220-char blinded excerpt for prompt display
        compact_excerpt = re.sub(r"\s+", " ", blinded).strip()[:240]

        records.append({
            "game_id": gid,
            "mid": r.get("mid"),
            "sport": sport_up,
            "date": str(r.get("date") or "")[:10],
            "spread": spread_val,
            "total": total_val,
            "home_margin": round(home_margin, 1),
            "home_cover_margin": round(home_cover_margin, 2),
            "reg_home_cover_margin": round(reg_home_cover_margin, 2),
            "went_to_ot": went_to_ot,
            "ot_flipped_outcome": ot_flipped_outcome,
            "in_game_injury_fluke": in_game_injury_fluke,
            "process_reliability_weight": process_reliability_weight,
            "process_note": process_note,
            "blinded_pick": blinded_pick,
            "result": r.get("result"),
            "average_score": float(r["average_score"]) if r.get("average_score") is not None else None,
            "score_gemini": float(r["score_gemini"]) if r.get("score_gemini") is not None else None,
            "score_openai": float(r["score_openai"]) if r.get("score_openai") is not None else None,
            "factors": factors,
            "tokens": tokens,
            "excerpt": compact_excerpt,
        })

    try:
        KNN_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        KNN_CACHE_PATH.write_text(json.dumps(records), encoding="utf-8")
    except Exception:
        pass

    return records


def compute_candidate_similarity(
    target_sport: str,
    target_spread: Optional[float],
    target_total: Optional[float],
    target_factors: Dict[str, float],
    target_tokens: Dict[str, float],
    cand: Dict[str, Any],
    flipped: bool,
    weights: Dict[str, float],
) -> Tuple[float, List[str]]:
    """
    Computes similarity score in [0, 100] between target game and a historical
    candidate in either Original (`flipped=False`) or Home/Road-Flipped (`flipped=True`)
    orientation.
    """
    cand_spread = cand.get("spread")
    if cand_spread is not None and flipped:
        cand_spread = -cand_spread
    cand_total = cand.get("total")

    total_weight = 0.0
    matched_score = 0.0
    shared_angles: List[str] = []

    # 1. Spread proximity (with perspective flip!)
    w_sp = weights.get("spread_proximity", 1.60)
    if target_spread is not None and cand_spread is not None:
        sp_diff = abs(target_spread - cand_spread)
        sp_sim = max(0.0, 1.0 - (sp_diff / 10.0))
        matched_score += w_sp * sp_sim
        total_weight += w_sp
        if sp_diff <= 2.0:
            shared_angles.append(f"spread≈{cand_spread:+.1f}")

    # 2. Total proximity
    w_tot = weights.get("total_proximity", 0.80)
    if target_total is not None and cand_total is not None and target_total > 0 and cand_total > 0:
        tot_diff = abs(target_total - cand_total)
        scale = 18.0 if target_sport in ("NBA", "CBB", "WNBA") else (10.0 if target_sport in ("NFL", "CFB") else 2.5)
        tot_sim = max(0.0, 1.0 - (tot_diff / scale))
        matched_score += w_tot * tot_sim
        total_weight += w_tot

    # 3. Subjective / Fundamental Factors
    cand_factors = cand.get("factors") or {}
    for factor_name in FACTOR_PATTERNS.keys():
        w_f = weights.get(factor_name, 1.0)
        t_val = float(target_factors.get(factor_name, 0.0))
        c_val = float(cand_factors.get(factor_name, 0.0))
        if t_val > 0.0 or c_val > 0.0:
            sim_f = 1.0 - abs(t_val - c_val)
            matched_score += w_f * sim_f
            total_weight += w_f
            if t_val > 0.3 and c_val > 0.3:
                shared_angles.append(factor_name.replace("_", " "))

    # 4. Blinded handicap text cosine similarity (with Home/Away token swap when flipped)
    w_txt = weights.get("blinded_text_cosine", 2.00)
    cand_tokens = cand.get("tokens") or {}
    if flipped and cand_tokens:
        swapped = {}
        for k, v in cand_tokens.items():
            if k == "[home_team]":
                swapped["[away_team]"] = v
            elif k == "[away_team]":
                swapped["[home_team]"] = v
            else:
                swapped[k] = v
        cand_tokens = swapped

    if target_tokens and cand_tokens:
        txt_sim = cosine_sim_sparse(target_tokens, cand_tokens)
        matched_score += w_txt * txt_sim
        total_weight += w_txt

    if total_weight <= 0.0:
        return 50.0, shared_angles
    sim_pct = round(100.0 * (matched_score / total_weight), 1)
    return sim_pct, shared_angles


def find_closest_blinded_contests(
    sport: str,
    spread: Optional[float],
    total: Optional[float],
    target_blinded_text: str = "",
    exclude_game_id: Optional[int] = None,
    k: int = 5,
) -> List[Dict[str, Any]]:
    """
    Searches the historical contest database and DOUBLES the search radius by
    evaluating every historical contest in both Original (`Home, Road, +spread`)
    and Flipped (`Road->Home, Home->Road, -spread, -cover_margin`) orientations.
    """
    index = build_or_load_historical_knn_index()
    if not index:
        return []

    weights = load_knn_weights()
    sport_up = (sport or "").upper().strip()
    target_factors = extract_subjective_factors(target_blinded_text)
    target_tokens = extract_blinded_tokens(target_blinded_text)

    same_sport = [r for r in index if r.get("sport") == sport_up and r.get("game_id") != exclude_game_id]
    pool = same_sport if len(same_sport) >= k else [r for r in index if r.get("game_id") != exclude_game_id]

    candidates: List[Dict[str, Any]] = []
    for rec in pool:
        for flipped in (False, True):
            sim_score, shared_angles = compute_candidate_similarity(
                target_sport=sport_up,
                target_spread=spread,
                target_total=total,
                target_factors=target_factors,
                target_tokens=target_tokens,
                cand=rec,
                flipped=flipped,
                weights=weights,
            )
            eff_spread = (-rec["spread"] if (rec.get("spread") is not None and flipped) else rec.get("spread"))
            # Use regulation cover margin when OT flipped the result so OT luck doesn't distort KNN process
            base_cm = rec.get("reg_home_cover_margin") if rec.get("ot_flipped_outcome") else rec.get("home_cover_margin")
            eff_cover_margin = (
                -base_cm
                if (base_cm is not None and flipped)
                else base_cm
            )
            excerpt = flip_blinded_text_orientation(rec.get("excerpt", "")) if flipped else rec.get("excerpt", "")
            blinded_pick = flip_blinded_text_orientation(rec.get("blinded_pick", "")) if flipped else rec.get("blinded_pick", "")

            candidates.append({
                "game_id": rec["game_id"],
                "sport": rec["sport"],
                "date": rec["date"],
                "orientation": "Flipped (Home↔Road, -Spread)" if flipped else "Original (Home/Road)",
                "similarity": sim_score,
                "spread": eff_spread,
                "total": rec.get("total"),
                "home_cover_margin": eff_cover_margin,
                "went_to_ot": bool(rec.get("went_to_ot")),
                "ot_flipped_outcome": bool(rec.get("ot_flipped_outcome")),
                "process_reliability_weight": float(rec.get("process_reliability_weight", 1.0)),
                "process_note": rec.get("process_note") or "Clean Regulation (1.0x wt)",
                "blinded_pick": blinded_pick,
                "pick_result": "WIN" if rec.get("result") is True else ("LOSS" if rec.get("result") is False else "PUSH"),
                "average_score": rec.get("average_score"),
                "score_gemini": rec.get("score_gemini"),
                "score_openai": rec.get("score_openai"),
                "shared_angles": shared_angles or ["line/sport structure"],
                "excerpt": excerpt,
            })

    candidates.sort(key=lambda x: x["similarity"], reverse=True)

    # Deduplicate so we don't return both Original and Flipped of the exact same game_id
    selected: List[Dict[str, Any]] = []
    used_gids = set()
    for c in candidates:
        if c["game_id"] in used_gids:
            continue
        used_gids.add(c["game_id"])
        selected.append(c)
        if len(selected) >= k:
            break
    return selected


def smooth_win_probability_to_score(win_prob: float) -> float:
    """
    Smoothly maps a true Win/Loss or Over/Under probability `win_prob` in [0.0, 1.0]
    onto Betsy's 0.0 - 10.0 score scale so that:
      - 50.0% true W/L or O/U probability -> 5.00 / 10 (neutral coin-flip baseline)
      - 52.4% (-110 breakeven)            -> 5.60 / 10
      - 55.0%                             -> 6.25 / 10
      - 58.0%                             -> 7.00 / 10
      - 61.1%                             -> 7.77 / 10 (Betsy 7.77+ top tier)
      - 64.0%                             -> 8.50 / 10
      - 46.0%                             -> 4.00 / 10 (Fade threshold)
    """
    p = max(0.05, min(0.95, float(win_prob)))
    # Each +1.0% probability above 50.0% corresponds to +0.25 score points around the center,
    # with smooth tanh saturation outside [1.8, 8.2].
    raw_sc = 5.0 + ((p - 0.50) * 25.0)
    if raw_sc > 8.2:
        raw_sc = 8.2 + 1.5 * math.tanh((raw_sc - 8.2) / 1.8)
    elif raw_sc < 1.8:
        raw_sc = 1.8 - 1.5 * math.tanh((1.8 - raw_sc) / 1.8)
    return round(max(0.5, min(9.8, raw_sc)), 2)


def compute_knn_smoothed_probability_and_score(neighbors: List[Dict[str, Any]], prior_n: float = 3.0) -> Dict[str, Any]:
    """
    Computes the Process-Filtered (OT & In-Game Injury De-Weighted) Bayesian-Smoothed
    True Win/Loss (or Over/Under) Probability and Probability-Smoothed Score across the
    matched historical KNN analogs.
    """
    if not neighbors:
        return {
            "true_win_prob_pct": 50.0,
            "smoothed_prob_score": 5.0,
            "process_weighted_ai_score": 5.0,
            "blended_knn_score": 5.0,
            "ot_fluke_count": 0,
        }

    weighted_wins = 0.0
    weighted_total = 0.0
    score_w_sum = 0.0
    score_val_sum = 0.0
    ot_flukes = 0

    for nb in neighbors:
        sim_w = max(0.10, float(nb.get("similarity", 50.0)) / 100.0)
        rel_w = float(nb.get("process_reliability_weight", 1.0))
        if rel_w < 1.0:
            ot_flukes += 1
        eff_w = sim_w * rel_w

        res_str = nb.get("pick_result")
        # If OT flipped the outcome, credit the regulation process rather than the OT fluke
        if nb.get("ot_flipped_outcome"):
            if res_str == "LOSS":
                res_str = "WIN"
            elif res_str == "WIN":
                res_str = "LOSS"

        if res_str == "WIN":
            weighted_wins += eff_w
            weighted_total += eff_w
        elif res_str == "LOSS":
            weighted_total += eff_w

        if nb.get("average_score") is not None:
            score_val_sum += eff_w * float(nb["average_score"])
            score_w_sum += eff_w

    # Bayesian Laplace shrinkage toward 50.0% base rate
    true_win_prob = (weighted_wins + prior_n * 0.50) / (weighted_total + prior_n)
    prob_score = smooth_win_probability_to_score(true_win_prob)
    hist_ai_score = (score_val_sum / score_w_sum) if score_w_sum > 0 else 5.0
    blended_score = round(0.60 * prob_score + 0.40 * hist_ai_score, 2)

    return {
        "true_win_prob_pct": round(true_win_prob * 100.0, 1),
        "smoothed_prob_score": prob_score,
        "process_weighted_ai_score": round(hist_ai_score, 2),
        "blended_knn_score": blended_score,
        "ot_fluke_count": ot_flukes,
    }


def generate_fundamental_knn_context(
    game_id: int,
    pick_text: Optional[str] = None,
    output_dir: str = "todays_splits",
    k_neighbors: int = 5,
) -> Optional[str]:
    """
    Generates a fast, splits-free Markdown context file for `game_id`:
    - Includes matchup metadata, lines (Spread, Total, Moneyline), Implied Team Totals,
      and SICScore Team Health / Injury unit grades if present in `sports.health_grades_gametime`.
    - Explicitly OMITS all betting splits (`tickets_*`, `cash_*`, handle gaps, RLM) to prevent
      double-counting and market-split bias in the LLM handicappers.
    - Includes the Top-K Blinded Historical KNN Analogs (with doubled search radius via
      Home↔Road and Spread flipping) and the Positive-R Cover-Margin Calibration Rubric.
    """
    conn = None
    try:
        conn = psycopg2.connect(DEFAULT_DB_DSN)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT
                    id, rot, sport, date, home_team, away_team, status,
                    line_spread_dk, line_spread_mgm, close_spread_pk, close,
                    line_total_dk, line_total_mgm, close_total_pk, close_t, total,
                    line_moneyline_dk, line_moneyline_mgm, close_ml_pk, close_ml,
                    juice_spread_dk, juice_total_dk
                FROM sports.data
                WHERE id = %s
                """,
                (game_id,),
            )
            game = cur.fetchone()
            if not game:
                return None

            # Fetch SICScore injury / health grades if available (pure on-field injury data, not betting splits)
            health_rows = []
            try:
                cur.execute(
                    """
                    SELECT team, team_overall, offense, defense, sic_edge,
                           run_offense, pass_offense, run_defense, pass_defense
                    FROM sports.health_grades_gametime
                    WHERE sports_data_id = %s
                    """,
                    (game_id,),
                )
                health_rows = cur.fetchall()
            except Exception:
                health_rows = []

            # Fetch any existing blinded situational notes from temp.picks for this game
            existing_notes = []
            try:
                cur.execute(
                    """
                    SELECT pick_text, prediction_gemini_text, prediction_openai_text, ai_summary
                    FROM temp.picks
                    WHERE sports_data_id = %s
                    LIMIT 3
                    """,
                    (game_id,),
                )
                for pr in cur.fetchall():
                    for col in ("prediction_gemini_text", "prediction_openai_text", "ai_summary"):
                        if pr.get(col):
                            existing_notes.append(str(pr[col]))
            except Exception:
                pass
    except Exception as exc:
        print(f"[fundamental_knn] Error generating context for game_id={game_id}: {exc}")
        return None
    finally:
        if conn:
            conn.close()

    sport = (game.get("sport") or "").upper()
    home_team = game.get("home_team") or "Home"
    away_team = game.get("away_team") or "Away"
    game_date = game.get("date")

    spread_val = None
    for k_sp in ("line_spread_dk", "line_spread_mgm", "close_spread_pk", "close"):
        if game.get(k_sp) is not None:
            try:
                spread_val = float(game[k_sp])
                break
            except (TypeError, ValueError):
                pass

    total_val = None
    for k_tot in ("line_total_dk", "line_total_mgm", "close_total_pk", "close_t", "total"):
        if game.get(k_tot) is not None:
            try:
                total_val = float(game[k_tot])
                break
            except (TypeError, ValueError):
                pass

    ml_val = None
    for k_ml in ("line_moneyline_dk", "line_moneyline_mgm", "close_ml_pk", "close_ml"):
        if game.get(k_ml) is not None:
            try:
                ml_val = float(game[k_ml])
                break
            except (TypeError, ValueError):
                pass

    combined_seed_text = " ".join([pick_text or ""] + existing_notes)
    blinded_seed = blind_handicap_text(combined_seed_text, home_team=home_team, away_team=away_team)

    neighbors = find_closest_blinded_contests(
        sport=sport,
        spread=spread_val,
        total=total_val,
        target_blinded_text=blinded_seed,
        exclude_game_id=game_id,
        k=k_neighbors,
    )

    lines: List[str] = [
        f"# Fundamental & Blinded-KNN Context: {away_team} @ {home_team}",
        f"**Sport:** {sport} | **Date:** {game_date} | **Game ID:** {game_id}",
    ]
    if pick_text:
        lines.append(f"**Target Pick Under Evaluation:** `{pick_text}`")
    lines.extend([
        "",
        "> **NOTE ON MARKET SPLITS (ANTI-BIAS PROTOCOL):** Raw betting splits (ticket %, cash %, handle gaps, RLM) are intentionally excluded from this context. Betsy's decision trees and Foundation ROI Model evaluate market splits separately. Evaluate this play strictly on **on-field matchup fundamentals, injury clusters, situational spots, and the blinded historical KNN analogs below**.",
        "",
        "## 1. Baseline Matchup Pricing (Splits-Free)",
        f"- **Home Spread ({home_team}):** {f'{spread_val:+.1f}' if spread_val is not None else 'N/A'}",
        f"- **Game Total (Over/Under):** {f'{total_val:.1f}' if total_val is not None else 'N/A'}",
        f"- **Reference Moneyline:** {f'{ml_val:+.0f}' if ml_val is not None else 'N/A'}",
    ])

    if spread_val is not None and total_val is not None and total_val > 0:
        home_imp = (total_val - spread_val) / 2.0
        away_imp = (total_val + spread_val) / 2.0
        if home_imp > 0 and away_imp > 0:
            lines.append(
                f"- **Implied Team Totals:** {away_team} **{away_imp:.1f}** | {home_team} **{home_imp:.1f}**"
            )

    if health_rows:
        lines.extend([
            "",
            "## 2. On-Field Unit Health & Injury Grades (SICScore)",
            "| Team | Overall | Offense | Defense | Run Off | Pass Off | Run Def | Pass Def | SIC Edge |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ])
        for hr in health_rows:
            lines.append(
                f"| **{hr.get('team')}** | {hr.get('team_overall', 'N/A')} | {hr.get('offense', 'N/A')} | "
                f"{hr.get('defense', 'N/A')} | {hr.get('run_offense', 'N/A')} | {hr.get('pass_offense', 'N/A')} | "
                f"{hr.get('run_defense', 'N/A')} | {hr.get('pass_defense', 'N/A')} | {hr.get('sic_edge', 'N/A')} |"
            )

    lines.extend([
        "",
        "## 3. Empirical Cover-Margin Factor Correlations (`r` with Win/Cover Margin)",
        "- **UPREGULATE (Proven Positive Cover-Margin Drivers):**",
        "  1. **Run Defense Mismatch / Ground Dominance:** **+2.88 pts** cover margin overall (**+8.40 pts** in CFB when top-25 rush offense faces >90th rush defense).",
        "  2. **Secondary / CB Cluster Injury Mismatch:** **+2.23 pts** cover margin overall (**+3.56 pts** in CFB) when multiple starting DBs/CBs are out vs. a capable passing attack.",
        "  3. **Pace / Tempo Mismatch (+1.32 pts) & Revenge / Ex-Player Inside Info (+1.15 pts):** Validated secondary catalysts when paired with trench or coverage edges.",
        "- **DOWNREGULATE / FADE (`VERY_BAD_BET` <= 3.5 when pick relies primarily on these negative-EV traps):**",
        "  1. **Lookahead / Letdown / Sandwich Spot:** **36.0% win rate (-3.94 pts cover margin, p=0.026)** — our #1 fade signal.",
        "  2. **Backup QB / Goalie / Bullpen Over-Adjustment:** **46.2% win rate (-2.44 pts cover margin)** — oddsmakers over-adjust lines for backups.",
        "  3. **Red Zone TD% / Goal-Line Efficiency:** **46.8% win rate (-1.49 pts cover margin, p=0.0056)** — high-variance noise that mean-reverts.",
        "  4. **Routine Weather Narratives (-0.83 pts overall; -3.81 pts in NFL) & Rest Advantage (-0.58 pts, 42.0% win):** Already priced into the opener.",
        "",
        "## 4. Blinded Historical KNN Contests (Search Radius Doubled via Home↔Road & Spread Flip)",
        "Each analog below is team-blinded (`[HOME_TEAM]` vs `[AWAY_TEAM]`) and matched by spread/total structure and subjective situational factors. Overtime (`is_overtime`) and in-game injury flukes are automatically down-weighted (`0.20x-0.35x`) and regulation scores are used when OT flipped an Under/Spread so result luck does not distort process probability:",
    ])

    if neighbors:
        knn_prob_stats = compute_knn_smoothed_probability_and_score(neighbors)
        lines.append("")
        lines.append(
            f"- **Smoothed True W/L (or O/U) Probability (Process-Adjusted):** **{knn_prob_stats['true_win_prob_pct']:.1f}%** "
            f"(Probability-Smoothed Score: **`{knn_prob_stats['smoothed_prob_score']:.2f}/10`** | "
            f"Process-Blended KNN Score: **`{knn_prob_stats['blended_knn_score']:.2f}/10`** | "
            f"OT/Injury Flukes De-Weighted: `{knn_prob_stats['ot_fluke_count']}`)"
        )
        lines.append("")
        lines.append("| Rank | Sim % | Orientation | Spread / Total | Blinded Historical Pick | Historical AI Score | Pick Result | Reg/Adj Cover Margin | Process Reliability | Shared Situational Angles |")
        lines.append("| :---: | :---: | :--- | :---: | :--- | :---: | :---: | :---: | :--- | :--- |")
        for idx, nb in enumerate(neighbors, 1):
            sp_s = f"{nb['spread']:+.1f}" if nb.get("spread") is not None else "N/A"
            tot_s = f"{nb['total']:.1f}" if nb.get("total") is not None else "N/A"
            ai_s = f"{nb['average_score']:.1f}" if nb.get("average_score") is not None else "N/A"
            cm_s = f"{nb['home_cover_margin']:+.1f} pts" if nb.get("home_cover_margin") is not None else "N/A"
            proc_s = nb.get("process_note") or "Clean Regulation (1.0x wt)"
            angles_s = ", ".join(nb.get("shared_angles") or ["structure"])
            lines.append(
                f"| #{idx} | **{nb['similarity']:.1f}%** | {nb['orientation']} | `{sp_s}` / `{tot_s}` | "
                f"{nb.get('blinded_pick') or 'Matchup Play'} | `{ai_s}/10` | **{nb['pick_result']}** | `{cm_s}` | {proc_s} | {angles_s} |"
            )
        lines.append("")
        for idx, nb in enumerate(neighbors[:3], 1):
            if nb.get("excerpt"):
                lines.append(f"- **Analog #{idx} Blinded Handicap Excerpt ({nb['date']}):** *\"{nb['excerpt']}...\"*")
    else:
        lines.append("- *No closely matched historical text analogs in cache for this sport/line window; rely directly on on-field fundamentals and the cover-margin factor rubric above.*")

    os.makedirs(output_dir, exist_ok=True)
    filepath = os.path.join(output_dir, f"fundamental_knn_{game_id}.md")
    with open(filepath, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    return os.path.abspath(filepath)


def generate_fundamental_markdown_from_context(
    context: Dict[str, Any],
    pick_text: str = "",
    cursor: Any = None,
    k_neighbors: int = 5,
) -> str:
    """
    Given a `sports.data` context dictionary (from `splits_helper.find_game_in_db`
    or `django.sports.analysis.fetch_game_context`), builds the complete splits-free
    Fundamental + Positive-R Cover-Margin + Blinded Historical KNN Markdown string.
    """
    if not context:
        return (
            "## Matchup Context Unavailable in Database\n"
            f"Target Pick: `{pick_text}`\n\n"
            "Evaluate this play strictly using on-field matchup fundamentals, injury reports, "
            "and empirical cover-margin drivers (Run Defense Mismatch, Secondary/CB Cluster Injuries, "
            "Pace/Tempo, Revenge/Ex-Player Inside Info), while fading Lookahead/Sandwich Spots, "
            "Backup QB/Goalie over-adjustments, Red Zone TD% regression, and Routine Weather/Rest narratives.\n"
        )

    game_id = context.get("id")
    if game_id:
        out_path = generate_fundamental_knn_context(
            int(game_id),
            pick_text=pick_text,
            output_dir=str(REPO_DIR / "todays_splits"),
            k_neighbors=k_neighbors,
        )
        if out_path and os.path.isfile(out_path):
            try:
                with open(out_path, "r", encoding="utf-8") as fh:
                    return fh.read()
            except Exception:
                pass

    # Fallback if game_id is missing from dict
    sport = (context.get("sport") or "").upper()
    home_team = context.get("home_team") or "Home"
    away_team = context.get("away_team") or "Away"
    game_date = context.get("date") or "N/A"
    spread_val = None
    for k_sp in ("line_spread_dk", "close_spread_pk", "close"):
        if context.get(k_sp) is not None:
            try:
                spread_val = float(context[k_sp])
                break
            except (TypeError, ValueError):
                pass
    total_val = None
    for k_tot in ("line_total_dk", "close_total_pk", "close_t", "total"):
        if context.get(k_tot) is not None:
            try:
                total_val = float(context[k_tot])
                break
            except (TypeError, ValueError):
                pass

    blinded_seed = blind_handicap_text(pick_text or "", home_team=home_team, away_team=away_team)
    neighbors = find_closest_blinded_contests(
        sport=sport,
        spread=spread_val,
        total=total_val,
        target_blinded_text=blinded_seed,
        k=k_neighbors,
    )
    lines = [
        f"# Fundamental & Blinded-KNN Context: {away_team} @ {home_team}",
        f"**Sport:** {sport} | **Date:** {game_date}",
        f"**Target Pick Under Evaluation:** `{pick_text}`",
        "",
        "## 1. Baseline Matchup Pricing (Splits-Free)",
        f"- **Home Spread ({home_team}):** {f'{spread_val:+.1f}' if spread_val is not None else 'N/A'}",
        f"- **Game Total (Over/Under):** {f'{total_val:.1f}' if total_val is not None else 'N/A'}",
    ]
    if neighbors:
        lines.extend([
            "",
            "## 2. Blinded Historical KNN Contests (Doubled Radius via Home↔Road & Spread Flip)",
            "| Rank | Sim % | Orientation | Spread / Total | Blinded Historical Pick | Historical AI Score | Pick Result | Home Cover Margin |",
            "| :---: | :---: | :--- | :---: | :--- | :---: | :---: | :---: |",
        ])
        for idx, nb in enumerate(neighbors, 1):
            sp_s = f"{nb['spread']:+.1f}" if nb.get("spread") is not None else "N/A"
            tot_s = f"{nb['total']:.1f}" if nb.get("total") is not None else "N/A"
            ai_s = f"{nb['average_score']:.1f}" if nb.get("average_score") is not None else "N/A"
            cm_s = f"{nb['home_cover_margin']:+.1f} pts" if nb.get("home_cover_margin") is not None else "N/A"
            lines.append(
                f"| #{idx} | **{nb['similarity']:.1f}%** | {nb['orientation']} | `{sp_s}` / `{tot_s}` | "
                f"{nb.get('blinded_pick') or 'Matchup Play'} | `{ai_s}/10` | **{nb['pick_result']}** | `{cm_s}` |"
            )
    return "\n".join(lines) + "\n"


def sanitize_context_text_for_v2(text: str) -> str:
    """
    Strips any legacy raw betting splits tables (`| DraftKings |`, `| Circa |`,
    `Percent cells are tickets/cash/gap`, `Pikkit movement:`, `Pikkit volume:`,
    `Displayed Betting Splits`) if a legacy snapshot file is passed to a v2 handicapper.
    """
    if not text:
        return ""
    out_lines = []
    skip_code_block = False
    for line in text.splitlines():
        l_strip = line.strip()
        l_low = l_strip.lower()
        if "displayed betting splits for alert" in l_low:
            skip_code_block = True
            continue
        if skip_code_block:
            if l_strip.startswith("```") and "```text" not in l_low:
                skip_code_block = False
            continue
        if any(
            marker in l_low
            for marker in (
                "percent cells are tickets/cash/gap",
                "| source | away spread t/c/g |",
                "| draftkings |",
                "| circa |",
                "| pikkit |",
                "| sportsbettingdime |",
                "| playerprops |",
                "| combined gap |",
                "pikkit movement:",
                "pikkit volume:",
            )
        ):
            continue
        out_lines.append(line)
    return "\n".join(out_lines).strip()


def generate_game_fundamental_knn_context(
    c: Any,
    gameid: Any,
    date_str: str = "",
    sport_code: str = "",
    pick_text: str = "",
    context_id: Any = None,
    write_missing_context: bool = False,
    sports_data_id: Optional[int] = None,
) -> Optional[str]:
    """
    Drop-in splits-free replacement for `splits_helper.generate_game_splits_context`.
    Finds the game in `sports.data` (using `splits_helper.find_game_in_db`), builds
    the Splits-Free Fundamental + Positive-R Cover-Margin + Blinded Historical KNN
    Markdown file in `todays_splits/fundamental_knn_<tag>.md`, and returns the
    basename `fundamental_knn_<tag>.md`.
    """
    from splits_helper import find_game_in_db

    splits_dir = REPO_DIR / "todays_splits"
    splits_dir.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", str(context_id or gameid or "game"))
    filename = f"fundamental_knn_{safe_id}.md"
    filepath = splits_dir / filename

    try:
        context = find_game_in_db(
            c,
            str(gameid or ""),
            date_str or "",
            sport_code or "",
            pick_text or "",
            sports_data_id=sports_data_id,
        )
        if not context:
            if not write_missing_context:
                return None
            md_content = generate_fundamental_markdown_from_context({}, pick_text=pick_text)
        else:
            md_content = generate_fundamental_markdown_from_context(context, pick_text=pick_text, cursor=c)

        try:
            from pikkit_props_store import format_prop_market_telemetry_markdown
            mid_int = int(context_id) if str(context_id or "").isdigit() else None
            prop_md = format_prop_market_telemetry_markdown(
                c,
                pick_text or "",
                sports_data_id=(context.get("id") if context else sports_data_id),
                mid=mid_int,
                sport=sport_code or "",
            )
            if prop_md:
                md_content = md_content.rstrip() + "\n" + prop_md
        except Exception:
            pass

        filepath.write_text(md_content, encoding="utf-8")
        print(f"[fundamental_knn] Wrote splits-free fundamental + blinded-KNN context to {filepath}")
        return filename
    except Exception as exc:
        print(f"[fundamental_knn] Error in generate_game_fundamental_knn_context: {exc}")
        if write_missing_context:
            try:
                fallback_md = generate_fundamental_markdown_from_context({}, pick_text=pick_text)
                filepath.write_text(fallback_md, encoding="utf-8")
                return filename
            except Exception:
                pass
        return None


def run_blinding_experiment(sample_size: int = 250, k: int = 5, save_weights: bool = True) -> Dict[str, Any]:
    """
    Runs a leave-one-out team-blinded KNN experiment across historical graded contests
    to evaluate and calibrate the subjective factor distance weights without team-name
    or market-split leakage.
    """
    index = build_or_load_historical_knn_index(force_rebuild=True)
    usable = [r for r in index if r.get("average_score") is not None and r.get("home_cover_margin") is not None]
    if len(usable) < 20:
        return {"ok": False, "reason": f"Insufficient historical records ({len(usable)})"}

    subset = usable[:sample_size]
    base_weights = load_knn_weights()

    def _eval_weights(w: Dict[str, float]) -> Tuple[float, float]:
        score_errors = []
        cover_corrs = []
        for target in subset:
            t_sport = target["sport"]
            t_spread = target["spread"]
            t_total = target["total"]
            t_factors = target["factors"]
            t_tokens = target["tokens"]
            sims = []
            for cand in usable:
                if cand["game_id"] == target["game_id"]:
                    continue
                if cand["sport"] != t_sport:
                    continue
                for flipped in (False, True):
                    sim, _ = compute_candidate_similarity(
                        t_sport, t_spread, t_total, t_factors, t_tokens, cand, flipped, w
                    )
                    c_cm = -cand["home_cover_margin"] if flipped else cand["home_cover_margin"]
                    sims.append((sim, cand["average_score"], c_cm))
            if not sims:
                continue
            sims.sort(key=lambda x: x[0], reverse=True)
            top_k = sims[:k]
            w_sum = sum(max(1.0, s[0]) for s in top_k)
            pred_score = sum(max(1.0, s[0]) * s[1] for s in top_k) / w_sum
            pred_cm = sum(max(1.0, s[0]) * s[2] for s in top_k) / w_sum
            score_errors.append(abs(target["average_score"] - pred_score))
            cover_corrs.append((target["home_cover_margin"], pred_cm))

        mae_score = sum(score_errors) / len(score_errors) if score_errors else 9.99
        return round(mae_score, 4), len(score_errors)

    baseline_mae, n_eval = _eval_weights(base_weights)
    best_weights = dict(base_weights)
    best_mae = baseline_mae

    # Coordinate refinement on factor weights to minimize blinded score MAE
    for factor_key in list(best_weights.keys()):
        for mult in (0.8, 1.2):
            trial = dict(best_weights)
            trial[factor_key] = round(base_weights[factor_key] * mult, 3)
            mae, _ = _eval_weights(trial)
            if mae < best_mae:
                best_mae = mae
                best_weights = trial

    if save_weights:
        KNN_WEIGHTS_PATH.write_text(
            json.dumps(
                {
                    "source": "BLINDED_LEAVE_ONE_OUT_EXPERIMENT",
                    "evaluated_samples": n_eval,
                    "baseline_blinded_score_mae": baseline_mae,
                    "optimized_blinded_score_mae": best_mae,
                    "updated_at": datetime.datetime.now().isoformat(),
                    "weights": best_weights,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    return {
        "ok": True,
        "evaluated_samples": n_eval,
        "baseline_blinded_score_mae": baseline_mae,
        "optimized_blinded_score_mae": best_mae,
        "weights": best_weights,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate splits-free Fundamental + Blinded-KNN context or run blinding experiment.")
    parser.add_argument("game_id", type=int, nargs="?", help="sports.data game ID")
    parser.add_argument("--pick-text", type=str, default=None, help="Optional pick text being evaluated")
    parser.add_argument("--rebuild-index", action="store_true", help="Force rebuild of the historical blinded KNN index")
    parser.add_argument("--run-blinding-experiment", action="store_true", help="Run leave-one-out team-blinded weight calibration experiment")
    args = parser.parse_args()

    if args.rebuild_index:
        idx = build_or_load_historical_knn_index(force_rebuild=True)
        print(f"Rebuilt blinded historical KNN index with {len(idx)} records.")

    if args.run_blinding_experiment:
        res = run_blinding_experiment()
        print(json.dumps(res, indent=2))
    elif args.game_id:
        out_path = generate_fundamental_knn_context(args.game_id, pick_text=args.pick_text)
        if out_path:
            print(out_path)
            with open(out_path, "r", encoding="utf-8") as f:
                print(f.read())
