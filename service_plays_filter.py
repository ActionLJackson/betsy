#!/usr/bin/env python3
"""
service_plays_filter.py
=======================
Controls which handicappers / service-play posts are permitted to post to
Slack `#ai-service-plays` (`C0AKB9QPHJ8`).

Active policy (enabled by default; set `AI_SERVICE_PLAYS_FILTER_ENABLED=0` to unpause all):
  1. Explicit trusted allowlist (with sport / non-prop scoping):
       - "Jonathan Davis" / "JD" (NHL — also dedicated `#vsin-nhl-ai-sorted`)
       - "Nigel Seeley" (Soccer / EPL)
       - "Lou Finocchiaro" (UFC only, non-prop)
       - "Eric Cohen" (CFB only, non-prop)
       - "Matt Youmans" (non-prop sides/totals)
       - "Ryan Kramer" (NFL & CFB non-prop sides/totals)
       - "Joe Lisi" (CFB non-prop)
       - "Al McMordie" (NFL non-prop)
       - "Brad Taylor" (non-prop sides/totals)
       - "Kelley Bydlon" (NBA non-prop sides/totals)
       - "John Jastremski" (non-prop sides/totals)
       - "Steve Fezzik" (NFL & CFB non-prop sides/totals)
       - "Mike Somich" (non-prop, MLB / Horse Racing)
       - Explicitly blocked: Zachary Cohen, Will Hill, Jensen Lewis, Dustin Swedelson, Wes Reynolds
       - Any comma-separated names in `AI_SERVICE_PLAYS_ALLOWLIST`
       - Note: `DrChao` is trusted on his dedicated `#sicsports` / `#sicscore` channel.
  2. Dynamic Long-Term History qualifier (`temp.picks` + `sports.data` outcomes):
       - All other VSiN handicappers are silently recorded and graded in `temp.picks`
         without posting to Slack or consuming AI model runs.
       - Automatically promotes any capper (excluding `DrChao`, who posts to `#sicsports`)
         who reaches >= 100 graded plays at >= 57.5% win rate (overall, full-game
         Sides/Totals, or within a single sport).
"""

from __future__ import annotations

import os
import re
import time
from typing import Dict, Optional, Set, Tuple

AI_SERVICE_PLAYS_CHANNEL_ID = "C0AKB9QPHJ8"
MIN_LONG_TERM_PLAYS = int(os.getenv("AI_SERVICE_PLAYS_MIN_PLAYS", "100"))
MIN_LONG_TERM_WIN_PCT = float(os.getenv("AI_SERVICE_PLAYS_MIN_WIN_PCT", "57.5"))

# Canonical normalized expert names explicitly trusted on #ai-service-plays
BASE_ALLOWED_EXPERTS: Set[str] = {
    "jonathan davis",
    "jd",
    "mike somich",
    "mike *somich",
    "nigel seeley",
    "lou finocchiaro",
    "eric cohen",
    "matt youmans",
    "ryan kramer",
    "joe lisi",
    "al mcmordie",
    "brad taylor",
    "kelley bydlon",
    "john jastremski",
    "steve fezzik",
}

# Experts explicitly blocked from Play & Fade / #ai-service-plays (even if dynamic history fluctuates)
BLOCKED_EXPERTS: Set[str] = {
    "zachary cohen",
    "zach cohen",
    "will hill",
    "jensen lewis",
    "dustin swedelson",
    "wes reynolds",
}

# Per-capper sport & prop scoping rules (sports=None means all sports; allow_props=False excludes player props)
EXPERT_SCOPE_RULES: Dict[str, dict] = {
    "lou finocchiaro": {"sports": {"UFC", "MMA"}, "allow_props": False},
    "eric cohen": {"sports": {"CFB", "NCAAF"}, "allow_props": False},
    "matt youmans": {"sports": None, "allow_props": False},
    "ryan kramer": {"sports": {"NFL", "CFB", "NCAAF"}, "allow_props": False},
    "joe lisi": {"sports": {"CFB", "NCAAF"}, "allow_props": False},
    "al mcmordie": {"sports": {"NFL"}, "allow_props": False},
    "brad taylor": {"sports": None, "allow_props": False},
    "kelley bydlon": {"sports": {"NBA"}, "allow_props": False},
    "john jastremski": {"sports": None, "allow_props": False},
    "steve fezzik": {"sports": {"NFL", "CFB", "NCAAF"}, "allow_props": False},
    "mike somich": {"sports": None, "allow_props": False},
    "mike *somich": {"sports": None, "allow_props": False},
}

# Regex patterns for matching unstructured RX Forum posts
BASE_RXFORUM_PATTERNS = [
    r"\bmike\s+somich\b",
    r"\bnigel\s+seeley\b",
    r"\blou\s+finocchiaro\b",
    r"\beric\s+cohen\b",
    r"\bmatt\s+youmans\b",
    r"\bryan\s+kramer\b",
    r"\bjoe\s+lisi\b",
    r"\bal\s+mcmordie\b",
    r"\bbrad\s+taylor\b",
    r"\bkelley\s+bydlon\b",
    r"\bjohn\s+jastremski\b",
    r"\bsteve\s+fezzik\b",
]

# Experts routed to dedicated channels (never auto-promoted into #ai-service-plays)
DEDICATED_CHANNEL_EXPERTS: Set[str] = {
    "drchao",
    "dr. chao",
    "dr chao",
    "david chao",
}

_DYNAMIC_CACHE: Tuple[float, Dict[str, dict]] = (0.0, {})
_CACHE_TTL_SECONDS = 900.0  # 15 minutes


def is_filter_enabled() -> bool:
    val = os.getenv("AI_SERVICE_PLAYS_FILTER_ENABLED", "1").strip().lower()
    return val not in ("0", "false", "no", "off")


def _norm_name(name: Optional[str]) -> str:
    if not name:
        return ""
    cleaned = re.sub(r"\s+", " ", str(name).strip().lower())
    return cleaned


def _env_extra_allowed() -> Set[str]:
    raw = os.getenv("AI_SERVICE_PLAYS_ALLOWLIST", "")
    if not raw.strip():
        return set()
    return {_norm_name(part) for part in raw.split(",") if _norm_name(part)}


def get_long_term_qualified_cappers(
    conn=None,
    min_plays: int = MIN_LONG_TERM_PLAYS,
    min_win_pct: float = MIN_LONG_TERM_WIN_PCT,
    force_refresh: bool = False,
    allow_heavy_regrade: bool = False,
) -> Dict[str, dict]:
    """
    Returns `{normalized_name: {"name": ..., "wins": ..., "losses": ..., "plays": ..., "win_pct": ..., "scope": ...}}`
    for all cappers in `temp.picks` meeting `plays >= min_plays` and `win_pct >= min_win_pct`.
    Checks All-Plays (`result IS NOT NULL`), Full-Game Sides/Totals (`NOT COALESCE(prop, FALSE)`),
    and single-sport specialization directly via fast SQL aggregation.
    Heavy full-history ORM regrading (`allow_heavy_regrade=True`) is reserved strictly for
    background primary-node maintenance jobs and never runs synchronously inside web requests.
    """
    global _DYNAMIC_CACHE
    now = time.time()
    cached_ts, cached_map = _DYNAMIC_CACHE
    if not force_refresh and cached_ts > 0 and (now - cached_ts) < _CACHE_TTL_SECONDS:
        return cached_map

    qualified: Dict[str, dict] = {}
    own_conn = False
    db_conn = conn
    try:
        if db_conn is None:
            import psycopg2
            dsn = os.environ.get(
                "SPORTS_DB_DSN",
                "dbname='sports' user='postgres' host='localhost' port='5432'",
            )
            db_conn = psycopg2.connect(dsn, connect_timeout=4)
            db_conn.autocommit = True
            own_conn = True

        from venv_python import is_standalone_mode
        is_web_replica = (not is_standalone_mode()) and os.environ.get("DISABLE_VSIN_BACKGROUND_CRON", "").strip() == "1"
        used_django_grading = False
        if allow_heavy_regrade and not is_web_replica and "django.conf" in __import__("sys").modules:
            try:
                from django.conf import settings as dj_settings
                if getattr(dj_settings, "configured", False):
                    from sports.models import VsinPick
                    from sports.vsin import merge_vsin_picks, build_vsin_historical_analysis
                    db_rows = list(VsinPick.objects.all().order_by("-created_at", "-mid"))
                    all_sd_ids = [
                        p.sports_data_id for p in db_rows if p.sports_data_id and p.sports_data_id > 0
                    ]
                    games_map = {}
                    if all_sd_ids and db_conn is not None:
                        score_cols = [
                            "id", "home_team", "away_team", "sport", "date",
                            "away_score", "home_score", "away_reg_score", "home_reg_score",
                            "status", "is_final", "close", "close_t", "close_ml", "total",
                            "line_spread_dk", "line_total_dk", "line_moneyline_dk",
                            "close_spread_pk", "close_total_pk", "close_ml_pk",
                            "cover", "cover_t", "cover_ml",
                        ]
                        with db_conn.cursor() as gcur:
                            gcur.execute(
                                f"SELECT {', '.join(score_cols)} FROM sports.data WHERE id = ANY(%s);",
                                (list(set(all_sd_ids)),),
                            )
                            cols = [d[0] for d in gcur.description]
                            for r in gcur.fetchall():
                                games_map[r[0]] = dict(zip(cols, r))
                    all_merged = merge_vsin_picks([], db_rows, games_map=games_map)
                    # Persist any newly resolved full-game WIN/LOSS outcomes onto temp.picks.result
                    # so non-posted cappers build complete 100+ game graded records directly in SQL.
                    if db_conn is not None:
                        try:
                            win_mids = [
                                int(r["mid"]) for r in all_merged
                                if r.get("mid") and r.get("db_result") is None and (r.get("result_status") or r.get("result_label")) == "WIN"
                            ]
                            loss_mids = [
                                int(r["mid"]) for r in all_merged
                                if r.get("mid") and r.get("db_result") is None and (r.get("result_status") or r.get("result_label")) == "LOSS"
                            ]
                            if win_mids or loss_mids:
                                with db_conn.cursor() as ucur:
                                    if win_mids:
                                        ucur.execute("UPDATE temp.picks SET result = TRUE WHERE mid = ANY(%s) AND result IS NULL", (win_mids,))
                                    if loss_mids:
                                        ucur.execute("UPDATE temp.picks SET result = FALSE WHERE mid = ANY(%s) AND result IS NULL", (loss_mids,))
                                if not getattr(db_conn, "autocommit", False):
                                    db_conn.commit()
                        except Exception:
                            pass
                    for scope_key, subset in (
                        ("all_plays", all_merged),
                        ("sides_totals", [r for r in all_merged if not r.get("is_prop")]),
                    ):
                        ha = build_vsin_historical_analysis(subset, selected_model="all")
                        for e in ha.get("experts", []):
                            exp_name = e.get("name") or ""
                            norm = _norm_name(exp_name)
                            if not norm or norm in DEDICATED_CHANNEL_EXPERTS or norm in qualified:
                                continue
                            dec = int(e.get("wins", 0)) + int(e.get("losses", 0))
                            if dec >= min_plays:
                                pct = (100.0 * int(e["wins"])) / dec
                                if pct >= min_win_pct:
                                    qualified[norm] = {
                                        "name": exp_name,
                                        "wins": int(e["wins"]),
                                        "losses": int(e["losses"]),
                                        "plays": dec,
                                        "win_pct": round(pct, 2),
                                        "scope": scope_key,
                                    }
                    # Also check single-sport specialization (>= 100 plays at >= 57.5% in one sport)
                    from collections import defaultdict
                    sp_tally = defaultdict(lambda: [0, 0, ""])
                    for r in all_merged:
                        res_lbl = r.get("result_status") or r.get("result_label")
                        if res_lbl not in ("WIN", "LOSS"):
                            continue
                        exp_name = (r.get("expert_name") or "").strip()
                        norm = _norm_name(exp_name)
                        if not norm or norm in DEDICATED_CHANNEL_EXPERTS or norm in qualified:
                            continue
                        sp_code = (r.get("sport") or "").strip().upper() or "UNK"
                        if sp_code == "UNK":
                            continue
                        rec = sp_tally[(norm, sp_code)]
                        rec[2] = exp_name
                        if res_lbl == "WIN":
                            rec[0] += 1
                        else:
                            rec[1] += 1
                    for (norm, sp_code), (w_cnt, l_cnt, exp_name) in sp_tally.items():
                        if norm in qualified:
                            continue
                        dec = w_cnt + l_cnt
                        if dec >= min_plays:
                            pct = (100.0 * w_cnt) / dec
                            if pct >= min_win_pct:
                                qualified[norm] = {
                                    "name": exp_name,
                                    "wins": w_cnt,
                                    "losses": l_cnt,
                                    "plays": dec,
                                    "win_pct": round(pct, 2),
                                    "scope": f"sport:{sp_code}",
                                }
                    used_django_grading = True
            except Exception:
                used_django_grading = False

        if not used_django_grading:
            with db_conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        TRIM(expert_name) AS exp_name,
                        COUNT(*) FILTER (WHERE result IS NOT NULL) AS all_n,
                        COUNT(*) FILTER (WHERE result IS TRUE) AS all_w,
                        COUNT(*) FILTER (WHERE result IS FALSE) AS all_l,
                        COUNT(*) FILTER (WHERE result IS NOT NULL AND NOT COALESCE(prop, FALSE)) AS fg_n,
                        COUNT(*) FILTER (WHERE result IS TRUE AND NOT COALESCE(prop, FALSE)) AS fg_w,
                        COUNT(*) FILTER (WHERE result IS FALSE AND NOT COALESCE(prop, FALSE)) AS fg_l
                    FROM temp.picks
                    WHERE expert_name IS NOT NULL
                      AND TRIM(expert_name) != ''
                      AND LOWER(TRIM(expert_name)) NOT IN ('unknown expert', 'dk differential', 'goldmine props', 'propawinnabaego', 'user_ai')
                    GROUP BY TRIM(expert_name)
                    HAVING COUNT(*) FILTER (WHERE result IS NOT NULL) >= %s
                    """,
                    (min_plays,),
                )
                for exp_name, all_n, all_w, all_l, fg_n, fg_w, fg_l in cur.fetchall():
                    norm = _norm_name(exp_name)
                    if not norm or norm in DEDICATED_CHANNEL_EXPERTS:
                        continue
                    all_dec = int(all_w or 0) + int(all_l or 0)
                    if all_dec >= min_plays:
                        all_pct = (100.0 * int(all_w)) / all_dec
                        if all_pct >= min_win_pct:
                            qualified[norm] = {
                                "name": exp_name,
                                "wins": int(all_w),
                                "losses": int(all_l),
                                "plays": all_dec,
                                "win_pct": round(all_pct, 2),
                                "scope": "all_plays",
                            }
                            continue
                    fg_dec = int(fg_w or 0) + int(fg_l or 0)
                    if fg_dec >= min_plays:
                        fg_pct = (100.0 * int(fg_w)) / fg_dec
                        if fg_pct >= min_win_pct:
                            qualified[norm] = {
                                "name": exp_name,
                                "wins": int(fg_w),
                                "losses": int(fg_l),
                                "plays": fg_dec,
                                "win_pct": round(fg_pct, 2),
                                "scope": "sides_totals",
                            }
                # Single-sport specialization (>= min_plays at >= min_win_pct in one sport)
                cur.execute(
                    """
                    SELECT
                        TRIM(expert_name) AS exp_name,
                        UPPER(TRIM(sport)) AS sp_code,
                        COUNT(*) FILTER (WHERE result IS TRUE) AS sp_w,
                        COUNT(*) FILTER (WHERE result IS FALSE) AS sp_l
                    FROM temp.picks
                    WHERE expert_name IS NOT NULL
                      AND TRIM(expert_name) != ''
                      AND sport IS NOT NULL
                      AND TRIM(sport) != ''
                      AND result IS NOT NULL
                      AND LOWER(TRIM(expert_name)) NOT IN ('unknown expert', 'dk differential', 'goldmine props', 'propawinnabaego', 'user_ai')
                    GROUP BY TRIM(expert_name), UPPER(TRIM(sport))
                    HAVING COUNT(*) >= %s
                    """,
                    (min_plays,),
                )
                for exp_name, sp_code, sp_w, sp_l in cur.fetchall():
                    norm = _norm_name(exp_name)
                    if not norm or norm in DEDICATED_CHANNEL_EXPERTS or norm in qualified:
                        continue
                    sp_dec = int(sp_w or 0) + int(sp_l or 0)
                    if sp_dec >= min_plays:
                        sp_pct = (100.0 * int(sp_w)) / sp_dec
                        if sp_pct >= min_win_pct:
                            qualified[norm] = {
                                "name": exp_name,
                                "wins": int(sp_w),
                                "losses": int(sp_l),
                                "plays": sp_dec,
                                "win_pct": round(sp_pct, 2),
                                "scope": f"sport:{sp_code}",
                            }
        _DYNAMIC_CACHE = (now, qualified)
    except Exception as exc:
        print(f"[service_plays_filter] DB lookup warning (using cached/static allowlist): {exc}")
    finally:
        if own_conn and db_conn is not None:
            try:
                db_conn.close()
            except Exception:
                pass

    return qualified


def _normalize_scope_sport(sport: Optional[str]) -> str:
    sp = (sport or "").strip().upper()
    if sp in ("NCAAF", "NCAAFB", "COLLEGE FOOTBALL"):
        return "CFB"
    if sp in ("NCAAB", "NCAAM", "COLLEGE BASKETBALL"):
        return "CBB"
    if sp == "MMA":
        return "UFC"
    if sp in ("NIG", "EPL", "SOCCER", "UCL", "MLS"):
        return "SOC"
    if sp == "JD":
        return "NHL"
    return sp


def _matches_expert_scope(
    norm_expert: str,
    sport: Optional[str] = None,
    is_prop: Optional[bool] = None,
    pick_text: str = "",
) -> bool:
    rule = EXPERT_SCOPE_RULES.get(norm_expert)
    if rule is None:
        for base_name, base_rule in EXPERT_SCOPE_RULES.items():
            if re.search(rf"\b{re.escape(base_name)}\b", norm_expert):
                rule = base_rule
                break
    if not rule:
        return True
    if rule.get("allow_props") is False:
        if is_prop is True:
            return False
        if pick_text and re.search(
            r"\b(?:anytime\s+td|touchdown\s+scorer|passing\s+yards|rushing\s+yards|receiving\s+yards|"
            r"receptions|strikeouts|shots\s+on\s+goal|points\s*\+\s*rebounds|three[- ]pointers|"
            r"player\s+prop|1st\s+td|first\s+td|home\s+run|total\s+bases|hits\s*\+\s*runs)\b",
            pick_text,
            flags=re.IGNORECASE,
        ):
            return False
    allowed_sports = rule.get("sports")
    if allowed_sports and sport is not None and str(sport).strip():
        norm_sp = _normalize_scope_sport(sport)
        norm_allowed = {_normalize_scope_sport(s) for s in allowed_sports}
        if norm_sp not in norm_allowed:
            return False
    return True


def is_capper_allowed_for_ai_service_plays(
    expert_name: Optional[str],
    conn=None,
    sport: Optional[str] = None,
    is_prop: Optional[bool] = None,
    pick_text: str = "",
) -> bool:
    """
    Returns True if `expert_name` is allowed to post to `#ai-service-plays` and
    appear in Betsy GPT Plays & Fades (respecting per-capper sport & non-prop scopes).
    """
    if not is_filter_enabled():
        return True
    norm = _norm_name(expert_name)
    if not norm:
        return False
    if norm in BLOCKED_EXPERTS:
        return False
    for b_name in BLOCKED_EXPERTS:
        if len(b_name) >= 5 and re.search(rf"\b{re.escape(b_name)}\b", norm):
            return False
    allowed = BASE_ALLOWED_EXPERTS | _env_extra_allowed()
    if norm in allowed:
        return _matches_expert_scope(norm, sport=sport, is_prop=is_prop, pick_text=pick_text)
    # Handle "Steve Fezzik (VSiN)" or show suffixes if ever present
    for base_name in allowed:
        if re.search(rf"\b{re.escape(base_name)}\b", norm):
            return _matches_expert_scope(base_name, sport=sport, is_prop=is_prop, pick_text=pick_text)
    dyn = get_long_term_qualified_cappers(conn=conn)
    if norm in dyn:
        return _matches_expert_scope(norm, sport=sport, is_prop=is_prop, pick_text=pick_text)
    for q_norm in dyn:
        if len(q_norm) >= 5 and re.search(rf"\b{re.escape(q_norm)}\b", norm):
            return _matches_expert_scope(q_norm, sport=sport, is_prop=is_prop, pick_text=pick_text)
    return False


def is_message_allowed_for_ai_service_plays(
    message: Optional[str],
    expert_name: Optional[str] = None,
    conn=None,
) -> bool:
    """
    Evaluates whether a raw message or RX Forum post is allowed to post to `#ai-service-plays`.
    - If `expert_name` is provided, checks `is_capper_allowed_for_ai_service_plays`.
    - If `message` is in VSiN `"<Expert> -- <Pick>"` format, extracts `<Expert>` and checks it.
    - Otherwise (e.g., RX Forum post), checks for explicit Fezzik / Zach Cohen patterns
      or any dynamically qualified >=100-play, >=57.5% long-term capper name.
    """
    if not is_filter_enabled():
        return True
    if expert_name:
        return is_capper_allowed_for_ai_service_plays(expert_name, conn=conn)
    txt = (message or "").strip()
    if not txt:
        return False

    # Check VSiN "<Expert> -- <Pick>" prefix (strip Slack bold * if present)
    if " -- " in txt:
        prefix = txt.split(" -- ", 1)[0].replace("*", "").strip()
        if prefix and len(prefix) <= 45:
            return is_capper_allowed_for_ai_service_plays(prefix, conn=conn)

    low = txt.lower()
    for pat in BASE_RXFORUM_PATTERNS:
        if re.search(pat, low, flags=re.IGNORECASE):
            return True

    for extra in _env_extra_allowed():
        if extra and re.search(rf"\b{re.escape(extra)}\b", low):
            return True

    dyn = get_long_term_qualified_cappers(conn=conn)
    for q_norm in dyn:
        if len(q_norm) >= 5 and re.search(rf"\b{re.escape(q_norm)}\b", low):
            return True

    return False
