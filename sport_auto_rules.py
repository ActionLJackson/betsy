#!/usr/bin/env python3
"""
sport_auto_rules.py

Shared 45-day sliding-window rule engine, missed-5u criteria detector, and
3x-in-a-row advice auto-incorporation store used by both:
  - `check_starting_soon_alerts.py` (live alert gating)
  - `morning_alert_summary.py` (daily channel recaps & self-tuning)
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import os
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
SLIDING_WINDOW_DAYS = 45

DEFAULT_OVERRIDES_FILE = os.path.join(REPO_DIR, "sport_rule_overrides.json")
DEFAULT_STREAK_FILE = os.path.join(REPO_DIR, "rule_advice_streak.json")


def _norm_sport(raw: Optional[str]) -> str:
    sp = (raw or "").upper().strip()
    if sp.startswith("TEN") or sp in ("ATP", "WTA"):
        return "TEN"
    if sp.startswith("SOC") or sp in ("WORLD-CUP", "WORLDCUP", "SOCCER", "MLS", "WSOC"):
        return "SOC"
    if sp.startswith("CFB") or sp in ("NCAAF", "NCAAFB"):
        return "CFB"
    if sp.startswith("CBB") or sp in ("NCAAB", "COLLEGE_BASKETBALL", "COLLEGE-BASKETBALL"):
        return "CBB"
    if sp.startswith("NHL") or sp == "HOCKEY":
        return "NHL"
    if sp.startswith("NFL") or sp == "FOOTBALL":
        return "NFL"
    if sp.startswith("NBA") or sp == "BASKETBALL":
        return "NBA"
    if sp.startswith("UFC") or sp == "MMA":
        return "UFC"
    return sp


def load_sport_overrides(path: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    eff_path = path or DEFAULT_OVERRIDES_FILE
    if os.path.isfile(eff_path):
        try:
            with open(eff_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_sport_overrides(data: Dict[str, Dict[str, Any]], path: Optional[str] = None) -> None:
    eff_path = path or DEFAULT_OVERRIDES_FILE
    with open(eff_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)


def load_advice_streaks(path: Optional[str] = None) -> Dict[str, Any]:
    eff_path = path or DEFAULT_STREAK_FILE
    if os.path.isfile(eff_path):
        try:
            with open(eff_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"sports": {}, "applied_history": []}


def save_advice_streaks(data: Dict[str, Any], path: Optional[str] = None) -> None:
    eff_path = path or DEFAULT_STREAK_FILE
    with open(eff_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)


def check_sport_override_gates(
    sport: str,
    market: str,
    avg_score: Optional[float],
    openai_sc: Optional[float],
    gemini_sc: Optional[float],
    m_gap: float,
    avg_gap_per_src: float,
    oriented_lm: float,
    vol: Optional[float] = None,
    overrides_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[Optional[bool], Optional[str], Dict[str, Any]]:
    """
    Applies any auto-incorporated overrides from `sport_rule_overrides.json`.
    Returns `(forced_decision_or_None, reason_or_None, sport_cfg_dict)`.
    - If an override blocks the play, returns `(False, reason, cfg)`.
    - Otherwise returns `(None, None, cfg)` so baseline sport rules can also consult `cfg`
      (including `relax_keys` or tightened `ai_floor`).
    """
    sp = _norm_sport(sport)
    mkt = (market or "").lower().strip()
    ov_all = overrides_map if overrides_map is not None else load_sport_overrides()
    cfg = dict(ov_all.get(sp) or {})

    blocked_mkts = [str(m).lower() for m in (cfg.get("blocked_markets") or [])]
    if mkt in blocked_mkts:
        return False, f"{sp} {mkt} blocked by 45d auto-rule", cfg

    ai_floor = cfg.get("ai_floor")
    if ai_floor is not None and sp != "SOC":
        if avg_score is None or float(avg_score) < float(ai_floor):
            return False, f"{sp} AI {avg_score} < {float(ai_floor):.2f} (45d auto-rule)", cfg

    min_gem = cfg.get("min_gemini")
    if min_gem is not None and gemini_sc is not None and float(gemini_sc) < float(min_gem):
        return False, f"{sp} Gemini {float(gemini_sc):.1f} < {float(min_gem):.1f} (45d auto-rule)", cfg

    min_oai = cfg.get("min_openai")
    if min_oai is not None and openai_sc is not None and float(openai_sc) < float(min_oai):
        return False, f"{sp} OpenAI {float(openai_sc):.1f} < {float(min_oai):.1f} (45d auto-rule)", cfg

    min_lm = cfg.get("min_oriented_lm")
    if min_lm is not None and float(oriented_lm) < float(min_lm):
        return False, f"{sp} LM {float(oriented_lm):+.1f}% < {float(min_lm):+.1f}% (45d auto-rule)", cfg

    max_lm = cfg.get("max_oriented_lm")
    if max_lm is not None and float(oriented_lm) >= float(max_lm):
        return False, f"{sp} steam LM {float(oriented_lm):+.1f}% >= {float(max_lm):+.1f}% (45d auto-rule)", cfg

    min_gap_src = cfg.get("min_avg_gap_per_src")
    if min_gap_src is not None and float(avg_gap_per_src) < float(min_gap_src):
        return False, f"{sp} AvgGap/Src {float(avg_gap_per_src):.1f} < {float(min_gap_src):.1f} (45d auto-rule)", cfg

    max_sgap = cfg.get("max_side_gap")
    if max_sgap is not None and mkt in ("spread", "moneyline") and float(m_gap) >= float(max_sgap):
        return False, f"{sp} {mkt} gap {float(m_gap):.1f} >= {float(max_sgap):.0f} (45d auto-rule)", cfg

    min_vol = cfg.get("min_volume_usd")
    if min_vol is not None and vol is not None and float(vol) > 0 and float(vol) < float(min_vol):
        return False, f"{sp} volume ${float(vol):,.0f} < ${float(min_vol):,.0f} (45d auto-rule)", cfg

    return None, None, cfg


def classify_blocked_criteria(sport: str, reason: str, market: str = "") -> Tuple[str, str, Optional[Dict[str, Any]]]:
    """
    Maps a blocked/gated reason string to `(criteria_key, human_label, relax_patch_or_None)`.
    """
    sp = _norm_sport(sport)
    low = (reason or "").lower()
    mkt = (market or "").lower().strip()

    if "solo-carry" in low or "oai+gem" in low or "openai+gemini" in low:
        return "og_avg_70", "OpenAI+Gemini Avg < 7.0 guard", {"relax_keys": ["og_avg_70"]}
    if "team total" in low or "team_total" in low:
        return "non_nfl_tt", "Non-NFL Team Total filter", None
    if sp == "NBA" and ("gem" in low or "low-gap" in low):
        return "nba_gem_75", "NBA Gemini < 7.5 on low-gap (<20/src)", {"relax_keys": ["nba_gem_75"]}
    if sp == "CFB" and "rlm" in low:
        return "cfb_neg_rlm", "CFB negative RLM (< 0%) filter", {"relax_keys": ["cfb_neg_rlm"]}
    if sp == "NFL" and "moneyline" in low:
        return "nfl_moneyline", "NFL Moneyline filter", {"relax_keys": ["nfl_moneyline"]}
    if sp == "NHL" and ("puckline" in low or mkt == "spread" or "ml/total" in low):
        return "nhl_spread", "NHL puckline spread filter", {"relax_keys": ["nhl_spread"]}
    if sp == "SOC" and "gap" in low and "35" in low:
        return "soc_gap_35", "Soccer Side Gap >= 35 cap", {"relax_keys": ["soc_gap_35"]}
    if sp == "SOC" and "steam" in low:
        return "soc_steam_2", "Soccer Steam LM >= +2% cap", {"relax_keys": ["soc_steam_2"]}
    if "ai" in low and ("7.11" in low or "threshold" in low or "<" in low):
        return "ai_floor_711", f"{sp} AI < 7.11 floor", {"ai_floor": 6.90}
    return "other_gate", reason or f"{sp} filter", None


def _calc_stats(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    graded = [r for r in rows if r.get("outcome") in ("WIN", "LOSS")]
    pushes = sum(1 for r in rows if r.get("outcome") == "PUSH")
    wins = sum(1 for r in graded if r.get("outcome") == "WIN")
    losses = sum(1 for r in graded if r.get("outcome") == "LOSS")
    units = round(sum(float(r.get("units") or 0.0) for r in graded), 2)
    risk = sum(float(r.get("risk") or 1.0) for r in graded)
    n = wins + losses
    win_pct = round((wins / n * 100.0), 1) if n > 0 else 0.0
    roi = round((units / risk * 100.0), 1) if risk > 0 else 0.0
    return {
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "n": n,
        "win_pct": win_pct,
        "units": units,
        "roi": roi,
    }


def detect_missed_5u_night(
    sport: str,
    sport_rows: List[Dict[str, Any]],
    target_date: date,
    row_passes_fn: Callable[[Dict[str, Any]], bool],
    min_missed_units: float = 5.0,
    window_days: int = SLIDING_WINDOW_DAYS,
) -> Optional[Dict[str, Any]]:
    """
    Detects if the channel missed out on a >= +5.0u night on `target_date` by ignoring/blocking
    a specific criteria X (especially when criteria X has also been positive earlier in the 45d window).
    """
    sp = _norm_sport(sport)
    start_45 = target_date - timedelta(days=window_days - 1)

    yest_blocked = [
        r for r in sport_rows
        if r.get("date") == target_date
        and not row_passes_fn(r)
        and r.get("outcome") in ("WIN", "LOSS", "PUSH")
    ]
    if not yest_blocked:
        return None

    by_crit: Dict[str, List[Dict[str, Any]]] = {}
    meta_by_crit: Dict[str, Tuple[str, Optional[Dict[str, Any]]]] = {}
    for r in yest_blocked:
        ckey, clabel, rpatch = classify_blocked_criteria(
            sp, str(r.get("active_rule_reason") or ""), str(r.get("market") or "")
        )
        by_crit.setdefault(ckey, []).append(r)
        meta_by_crit[ckey] = (clabel, rpatch)

    best_missed: Optional[Dict[str, Any]] = None
    for ckey, rows_y in by_crit.items():
        st_y = _calc_stats(rows_y)
        if st_y["units"] < min_missed_units:
            continue

        # Check prior days in the 45d window for this exact same blocked criteria ("ignoring x criteria again")
        prior_rows = [
            r for r in sport_rows
            if start_45 <= r.get("date", target_date) < target_date
            and not row_passes_fn(r)
            and r.get("outcome") in ("WIN", "LOSS", "PUSH")
            and classify_blocked_criteria(sp, str(r.get("active_rule_reason") or ""), str(r.get("market") or ""))[0] == ckey
        ]
        prior_by_day: Dict[date, float] = {}
        for pr in prior_rows:
            d = pr["date"]
            prior_by_day[d] = prior_by_day.get(d, 0.0) + float(pr.get("units") or 0.0)
        prior_pos_days = sum(1 for u in prior_by_day.values() if u > 0)
        st_45 = _calc_stats(prior_rows + rows_y)

        # Require either repeated occurrence ("again": >=1 prior winning day in 45d) OR net positive 45d on that slice
        if prior_pos_days >= 1 or st_45["units"] >= min_missed_units:
            clabel, rpatch = meta_by_crit[ckey]
            cand = {
                "criteria_key": ckey,
                "criteria_label": clabel,
                "relax_patch": rpatch,
                "yest_stats": st_y,
                "w45_stats": st_45,
                "prior_positive_days": prior_pos_days,
            }
            if best_missed is None or st_y["units"] > best_missed["yest_stats"]["units"]:
                best_missed = cand

    return best_missed


def _merge_patch(existing_cfg: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(existing_cfg)
    for k, v in patch.items():
        if k in ("relax_keys", "blocked_markets"):
            cur_list = list(merged.get(k) or [])
            for item in (v or []):
                if item not in cur_list:
                    cur_list.append(item)
            merged[k] = cur_list
        else:
            merged[k] = v
    return merged


def evaluate_45d_suggestions_and_streak(
    sport: str,
    sport_rows: List[Dict[str, Any]],
    target_date: date,
    row_passes_fn: Callable[[Dict[str, Any]], bool],
    missed_5u: Optional[Dict[str, Any]] = None,
    dry_run: bool = False,
    window_days: int = SLIDING_WINDOW_DAYS,
    overrides_path: str = DEFAULT_OVERRIDES_FILE,
    streak_path: str = DEFAULT_STREAK_FILE,
) -> Dict[str, Any]:
    """
    Evaluates general trends on a 45-day sliding window (`window_days=45`), identifies the single
    highest-conviction actionable rule adjustment (if any), and applies the 3x-in-a-row governance rule:
      - 3 consecutive recommendations of the same `action_id` => auto-incorporates into `sport_rule_overrides.json`.
    """
    sp = _norm_sport(sport)
    start_45 = target_date - timedelta(days=window_days - 1)
    pool_45 = [
        r for r in sport_rows
        if start_45 <= r.get("date", target_date) <= target_date
        and r.get("outcome") in ("WIN", "LOSS")
    ]
    kept_45 = [r for r in pool_45 if row_passes_fn(r)]
    base_st = _calc_stats(kept_45)

    overrides_all = load_sport_overrides(overrides_path)
    cur_cfg = dict(overrides_all.get(sp) or {})

    candidates: List[Dict[str, Any]] = []

    # 1. Tightening candidates on currently kept 45d plays (must retain N >= 10 plays)
    if len(kept_45) >= 12:
        tighten_specs: List[Tuple[str, str, Callable[[Dict[str, Any]], bool], Dict[str, Any]]] = [
            (
                "ai_floor_725",
                "Raise AI floor to >= 7.25",
                lambda r: (r.get("avg_score") or 0.0) >= 7.25,
                {"ai_floor": 7.25},
            ),
            (
                "ai_floor_740",
                "Raise AI floor to >= 7.40",
                lambda r: (r.get("avg_score") or 0.0) >= 7.40,
                {"ai_floor": 7.40},
            ),
            (
                "min_gemini_75",
                "Require Gemini >= 7.5",
                lambda r: r.get("gemini") is None or float(r["gemini"]) >= 7.5,
                {"min_gemini": 7.5},
            ),
            (
                "min_openai_75",
                "Require OpenAI >= 7.5",
                lambda r: r.get("openai") is None or float(r["openai"]) >= 7.5,
                {"min_openai": 7.5},
            ),
            (
                "no_neg_rlm",
                "Block negative RLM (require LM >= 0%)",
                lambda r: float(r.get("oriented_lm") or 0.0) >= 0.0,
                {"min_oriented_lm": 0.0},
            ),
            (
                "cap_steam_2",
                "Cap steam at LM < +2.0%",
                lambda r: float(r.get("oriented_lm") or 0.0) < 2.0,
                {"max_oriented_lm": 2.0},
            ),
            (
                "min_gap_src_20",
                "Require Avg Gap/Source >= 20",
                lambda r: float(r.get("avg_gap_per_src") or 0.0) >= 20.0,
                {"min_avg_gap_per_src": 20.0},
            ),
            (
                "min_vol_100k",
                "Raise volume floor to >= $100k",
                lambda r: float(r.get("vol") or 0.0) >= 100000.0,
                {"min_volume_usd": 100000.0},
            ),
        ]

        for mkt_drop in ("spread", "moneyline", "total"):
            if mkt_drop not in (cur_cfg.get("blocked_markets") or []):
                mkt_rows = [r for r in kept_45 if r.get("market") == mkt_drop]
                mkt_st = _calc_stats(mkt_rows)
                if mkt_st["n"] >= 8 and mkt_st["units"] <= -3.5:
                    tighten_specs.append((
                        f"block_mkt_{mkt_drop}",
                        f"Drop {mkt_drop.upper()} alerts ({mkt_st['wins']}-{mkt_st['losses']}, {mkt_st['units']:+.2f}u over 45d)",
                        (lambda md: (lambda r: r.get("market") != md))(mkt_drop),
                        {"blocked_markets": [mkt_drop]},
                    ))

        for act_id, desc, pred, patch in tighten_specs:
            # Skip if already active in cur_cfg
            already_set = True
            for pk, pv in patch.items():
                if pk == "blocked_markets":
                    already_set = all(x in (cur_cfg.get("blocked_markets") or []) for x in pv)
                else:
                    already_set = cur_cfg.get(pk) == pv
            if already_set:
                continue

            sub = [r for r in kept_45 if pred(r)]
            if len(sub) == len(kept_45) or len(sub) < 10:
                continue
            st = _calc_stats(sub)
            unit_lift = round(st["units"] - base_st["units"], 2)
            roi_lift = round(st["roi"] - base_st["roi"], 1)
            if unit_lift >= 2.5 and roi_lift >= 4.0 and st["units"] > 0:
                candidates.append({
                    "action_id": f"{sp}:{act_id}",
                    "description": f"{desc} -> 45d `{st['wins']}-{st['losses']}` (`{st['win_pct']:.1f}%`, `{st['units']:+.2f}u`, `{unit_lift:+.2f}u` lift)",
                    "patch": patch,
                    "score": unit_lift + (roi_lift * 0.1),
                })

    # 2. Relaxation candidates when a blocked filter is leaving significant 45d profit on the table
    blocked_45 = [r for r in pool_45 if not row_passes_fn(r)]
    by_crit_45: Dict[str, List[Dict[str, Any]]] = {}
    meta_45: Dict[str, Tuple[str, Optional[Dict[str, Any]]]] = {}
    for r in blocked_45:
        ckey, clabel, rpatch = classify_blocked_criteria(
            sp, str(r.get("active_rule_reason") or ""), str(r.get("market") or "")
        )
        if rpatch:
            by_crit_45.setdefault(ckey, []).append(r)
            meta_45[ckey] = (clabel, rpatch)

    for ckey, c_rows in by_crit_45.items():
        clabel, rpatch = meta_45[ckey]
        if not rpatch:
            continue
        if "relax_keys" in rpatch and all(
            rk in (cur_cfg.get("relax_keys") or []) for rk in rpatch["relax_keys"]
        ):
            continue
        st_c = _calc_stats(c_rows)
        is_missed_trigger = bool(missed_5u and missed_5u.get("criteria_key") == ckey)
        if (st_c["n"] >= 8 and st_c["units"] >= 4.0 and st_c["win_pct"] >= 56.0) or (
            is_missed_trigger and st_c["units"] >= 3.0
        ):
            candidates.append({
                "action_id": f"{sp}:relax_{ckey}",
                "description": f"Relax *{clabel}* -> 45d blocked slice is `{st_c['wins']}-{st_c['losses']}` (`{st_c['win_pct']:.1f}%`, `{st_c['units']:+.2f}u`)",
                "patch": rpatch,
                "score": st_c["units"] + (2.0 if is_missed_trigger else 0.0),
            })

    candidates.sort(key=lambda x: x["score"], reverse=True)
    top = candidates[0] if candidates else None

    streaks_data = load_advice_streaks(streak_path)
    sports_map = streaks_data.setdefault("sports", {})
    sp_state = dict(sports_map.get(sp) or {})
    date_iso = target_date.isoformat()

    if top is None:
        if sp_state.get("last_date") != date_iso and not dry_run:
            sports_map[sp] = {
                "action_id": None,
                "streak": 0,
                "last_date": date_iso,
                "description": "",
            }
            save_advice_streaks(streaks_data, streak_path)
        return {"status": "none", "streak": 0, "action_id": None, "text": ""}

    act_id = top["action_id"]
    if sp_state.get("last_date") == date_iso and sp_state.get("action_id") == act_id:
        new_streak = int(sp_state.get("streak") or 1)
    elif sp_state.get("action_id") == act_id:
        new_streak = int(sp_state.get("streak") or 0) + 1
    else:
        new_streak = 1

    if new_streak >= 3:
        if not dry_run:
            overrides_all[sp] = _merge_patch(cur_cfg, top["patch"])
            save_sport_overrides(overrides_all, overrides_path)
            streaks_data.setdefault("applied_history", []).append({
                "sport": sp,
                "action_id": act_id,
                "description": top["description"],
                "patch": top["patch"],
                "applied_on": date_iso,
                "applied_at": datetime.utcnow().isoformat() + "Z",
            })
            sports_map[sp] = {
                "action_id": None,
                "streak": 0,
                "last_date": date_iso,
                "description": "",
            }
            save_advice_streaks(streaks_data, streak_path)
        return {
            "status": "incorporated",
            "streak": 3,
            "action_id": act_id,
            "patch": top["patch"],
            "text": f"⚙️ *Auto-incorporated rule change (3x in a row, 45d):* {top['description']}",
        }

    if not dry_run:
        sports_map[sp] = {
            "action_id": act_id,
            "streak": new_streak,
            "last_date": date_iso,
            "description": top["description"],
        }
        save_advice_streaks(streaks_data, streak_path)

    return {
        "status": "suggested",
        "streak": new_streak,
        "action_id": act_id,
        "patch": top["patch"],
        "text": f"💡 *Suggested change ({new_streak}/3, 45d):* {top['description']}",
    }
