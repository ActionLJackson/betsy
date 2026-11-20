#!/usr/bin/env python3
"""
check_propawinnabaego.py
------------------------
Dispatches Betsy's `#propawinnabaego` 3-Factor Consensus Prop System once per game in the
T-20m to T-30m pre-game window (`--min-minutes 10 --within-minutes 35`), naturally yielding
~1–2 plays per game (up to 2–3 Unders or Overs when multiple props clear the mathematical
consensus threshold, with no arbitrary 1-per-game hard cap).

The 3 Factors (each scored 0.0 to 10.0):
  1. **Factor 1 — Quantitative Pikkit + Book Juice + Full-Game Stat-Physics (`quant_score`)**:
     - Evaluates true two-way mainline props (`line_value > 0.5`, no stale lower lines, standard juice)
       for both extreme Public Over fades (BET UNDER) and Contrarian Overs with reverse book shading (BET OVER).
     - **Full-Game Macro Stat-Physics Tie-Breaker**:
       * When Sharps (Circa Cash) + LM/RLM push the **Full-Game OVER**, Player Points / Scoring / NHL SOG
         **UNDERs** are penalized while Points / Assists / **NHL SOG OVERs** and **NBA Rebounds** ("more
         field-goal attempts & bricks to go around") are boosted.
       * When Sharps + LM/RLM push the **Full-Game UNDER**, Player Points / NHL SOG **UNDERs** get a tailwind boost.
  2. **Factor 2 — Human Handicapper & Writeup Signal (`human_score`)**:
     - Incorporates VSiN cappers, Jonathan Davis (`JD`) NHL writeups/picks, and Dr. Chao (`DrChao`) injury
       angles (both direct prop picks and full-game total/side picks + revenge/situational writeup notes).
  3. **Factor 3 — OpenAI Medium-Effort Ranker (`ai_score`)**:
     - Runs a single batched OpenAI `reasoning_effort="medium"` query (`codex exec` with live web search)
       per upcoming game to score the top candidate props on:
       * **Motivational & Human Angles**: First return to former team's arena after a trade (teammates
         feeding the player for outlier SOG / shots), milestone chases, and beat-reporter lineup notes.
       * **Expected Matchup & Pace/Differential Dynamics**: Positional DvP, rim/perimeter defense injuries,
         and unexpectedly faster/slower pace (e.g., NBA Cup point-differential incentives, blowout risk).

Gold Bar Overlap Rule (`🥇🟨 GOLD BAR`):
  - `#goldmine-props` remains 100% pure to its standalone mathematical LOO sweetspot formula.
  - Whenever a play in `#propawinnabaego` ALSO qualifies in `#goldmine-props`, `#propawinnabaego` marks it
    with a **`🥇🟨 [GOLD BAR — ALSO IN #GOLDMINE-PROPS]`** badge!
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import psycopg2

from check_goldmine_props import (
    compute_full_game_total_pressure,
    ensure_goldmine_sent_table,
    evaluate_goldmine_candidates_for_window,
    make_goldmine_prop_key,
    post_to_slack,
)

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
DSN = os.environ.get("SPORTS_DB_DSN", "dbname=sports user=postgres host=localhost port=5432")
DEFAULT_CHANNEL = os.environ.get("PROPAWINNABAEGO_CHANNEL", "propawinnabaego")


def ensure_propawinnabaego_table(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS sports.propawinnabaego_alerts (
                alert_key TEXT PRIMARY KEY,
                sports_data_id INTEGER,
                sport TEXT,
                pick_text TEXT,
                direction TEXT,
                consensus_score DOUBLE PRECISION,
                quant_score DOUBLE PRECISION,
                human_score DOUBLE PRECISION,
                ai_score DOUBLE PRECISION,
                is_gold_bar BOOLEAN DEFAULT FALSE,
                ai_rationale TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
            """
        )
    conn.commit()


def _find_codex_bin() -> Optional[str]:
    env_bin = os.environ.get("CODEX_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    which_bin = shutil.which("codex")
    if which_bin and Path(which_bin).is_file():
        return which_bin
    for candidate in (
        "/opt/homebrew/bin/codex",
        "/usr/local/bin/codex",
        str(Path.home() / ".local/bin/codex"),
    ):
        if Path(candidate).is_file():
            return candidate
    return None


def _norm_tokens(text: str) -> List[str]:
    clean = re.sub(r"[^a-zA-Z\s]", " ", text or "").strip().lower()
    stop = {
        "over", "under", "pts", "reb", "ast", "yds", "sog", "points", "rebounds",
        "assists", "shots", "player", "total", "take", "in", "vs",
    }
    return [t for t in clean.split() if len(t) > 1 and t not in stop]


def _prop_direction(pick_text: str) -> str:
    low = (pick_text or "").lower()
    if "under" in low or re.search(r"\bu\s*\d", low):
        return "UNDER"
    if "over" in low or re.search(r"\bo\s*\d", low):
        return "OVER"
    return "YES"


def compute_stat_physics_adjustment(
    sport: str,
    stat_type: str,
    direction: str,
    lm_tot: Optional[float],
    c_circa_t: Optional[float],
    close_tot: Optional[float],
    close_sp: Optional[float],
) -> Tuple[float, str]:
    """
    Computes the Full-Game Macro Stat-Physics adjustment (-1.0 to +1.0 points on quant_score)
    and a human-readable explanation based on how full-game totals/spreads interact with the specific stat.
    """
    st = (stat_type or "").lower()
    sp = (sport or "").upper()
    tot_pressure = compute_full_game_total_pressure(lm_tot, c_circa_t)
    adj = 0.0
    notes: List[str] = []

    is_rebounds = "rebound" in st and "pts" not in st
    is_sog = "shot" in st or "sog" in st
    is_scoring = any(k in st for k in ("point", "pts", "three", "assist", "ast", "hits_runs_rbi", "passing", "rushing", "receiving"))

    if is_rebounds:
        # More pace / higher total -> more FG attempts ("more bricks to go around")
        if tot_pressure >= 1.5 or (close_tot is not None and sp == "NBA" and float(close_tot) >= 230.0):
            if direction == "OVER":
                adj += 0.60
                notes.append(f"Full-Game Pace/Total Over (`{tot_pressure:+.1f}`) -> more FG attempts/bricks for Rebounds OVER (`+0.60`)")
            else:
                adj += 0.15
                notes.append("Rebounds Under insulated from high shooting efficiency (`+0.15`)")
        elif tot_pressure <= -1.5:
            if direction == "UNDER":
                adj += 0.30
                notes.append(f"Slow Full-Game Total Under pressure (`{tot_pressure:+.1f}`) (`+0.30`)")
    elif is_sog and sp == "NHL":
        # Hockey: expected high-scoring / high-event games produce more SOG
        if tot_pressure >= 1.5 or (c_circa_t is not None and float(c_circa_t) >= 60.0):
            if direction == "OVER":
                adj += 0.75
                notes.append(f"NHL Full-Game Over Sharp/LM Pressure (`{tot_pressure:+.1f}`) -> high-event pace boosts SOG OVER (`+0.75`)")
            else:
                adj -= 0.70
                notes.append(f"NHL Full-Game Over Pressure (`{tot_pressure:+.1f}`) penalizes SOG UNDER (`-0.70`)")
        elif tot_pressure <= -1.5 or (c_circa_t is not None and float(c_circa_t) <= 40.0):
            if direction == "UNDER":
                adj += 0.65
                notes.append(f"NHL Full-Game Under Sharp/LM Pressure (`{tot_pressure:+.1f}`) boosts SOG UNDER (`+0.65`)")
            else:
                adj -= 0.55
                notes.append(f"NHL Full-Game Under Pressure (`{tot_pressure:+.1f}`) penalizes SOG OVER (`-0.55`)")
    elif is_scoring:
        # Player Points / PRA / Assists: Game Total Over pressure makes Points Under less appealing
        if tot_pressure >= 1.5:
            if direction == "UNDER":
                pen = min(0.85, 0.25 * tot_pressure)
                adj -= pen
                notes.append(f"Full-Game Total Over Pressure (`{tot_pressure:+.1f}`) tempers Points/Scoring UNDER (`-{pen:.2f}`)")
            else:
                bst = min(0.80, 0.25 * tot_pressure)
                adj += bst
                notes.append(f"Full-Game Total Over Pressure (`{tot_pressure:+.1f}`) boosts Scoring OVER (`+{bst:.2f}`)")
        elif tot_pressure <= -1.5:
            if direction == "UNDER":
                bst = min(0.80, 0.25 * abs(tot_pressure))
                adj += bst
                notes.append(f"Full-Game Total Under Pressure (`{tot_pressure:+.1f}`) boosts Scoring UNDER (`+{bst:.2f}`)")
            else:
                pen = min(0.80, 0.25 * abs(tot_pressure))
                adj -= pen
                notes.append(f"Full-Game Total Under Pressure (`{tot_pressure:+.1f}`) tempers Scoring OVER (`-{pen:.2f}`)")

    # Blowout spread check for NBA starter minutes
    if sp == "NBA" and close_sp is not None and abs(float(close_sp)) >= 12.5:
        if direction == "UNDER":
            adj += 0.25
            notes.append(f"Wide Spread (`{float(close_sp):+g}`) 4Q blowout rotation risk favors UNDER (`+0.25`)")
        else:
            adj -= 0.25
            notes.append(f"Wide Spread (`{float(close_sp):+g}`) 4Q blowout risk (`-0.25`)")

    return round(adj, 2), (" | ".join(notes) if notes else "Neutral full-game macro environment")


def load_jd_and_vsin_notes_for_teams(away_team: str, home_team: str) -> str:
    """
    Scans recent JD / VSiN markdown files in `todays_splits/` for any situational writeup
    mentioning the matchup teams or players (e.g., trade revenge return, pace, injuries).
    """
    splits_dir = Path(REPO_DIR) / "todays_splits"
    if not splits_dir.is_dir():
        return ""
    snippets: List[str] = []
    a_tok = (away_team or "").split()[-1].lower() if away_team else ""
    h_tok = (home_team or "").split()[-1].lower() if home_team else ""
    for fname in ("jd_picks.md", "zach_nba_picks.md", "nigel_soccer_picks.md", "pikkit_nhl.md"):
        fpath = splits_dir / fname
        if fpath.is_file():
            try:
                txt = fpath.read_text(encoding="utf-8", errors="replace")
                for line in txt.splitlines():
                    low = line.lower()
                    if (a_tok and a_tok in low) or (h_tok and h_tok in low):
                        snippets.append(line.strip()[:220])
                        if len(snippets) >= 6:
                            break
            except Exception:
                pass
    return "\n".join(snippets[:6])


def _player_matches_capper_pick(player_name: str, pick_text: str) -> bool:
    """
    Strict player-name matcher preventing single-first-name collisions (e.g. 'Josh Giddey' != 'Josh Hart').
    Requires full normalized player name substring OR (last_name >= 4 chars AND matching first initial).
    """
    p_toks = [t for t in re.sub(r"[^a-zA-Z\s]", " ", player_name or "").lower().split() if t not in {"jr", "sr", "ii", "iii", "iv"}]
    if not p_toks:
        return False
    txt_clean = " " + re.sub(r"[^a-zA-Z\s]", " ", pick_text or "").lower() + " "
    full_p = " ".join(p_toks)
    if len(full_p) >= 5 and f" {full_p} " in txt_clean:
        return True
    if len(p_toks) >= 2:
        first_i = p_toks[0][0]
        last_n = p_toks[-1]
        if len(last_n) >= 4 and re.search(rf"\b{re.escape(first_i)}[a-z]*\s+{re.escape(last_n)}\b", txt_clean):
            return True
    return False


def query_openai_medium_prop_ranker(
    sport: str,
    away_team: str,
    home_team: str,
    gdate_str: str,
    macro_summary: str,
    capper_notes: str,
    candidates: List[Dict[str, Any]],
    use_live_ai: bool = True,
) -> Dict[str, Tuple[float, str, bool]]:
    """
    Runs ONE batched OpenAI `reasoning_effort="medium"` query (`codex-gpt-astra`) for the game's
    elite candidate props. Never fabricates a high fallback score if Codex fails/times out.
    Returns `{candidate_id: (ai_score_0_to_10, one_sentence_rationale, ai_verified_bool)}`.
    """
    results: Dict[str, Tuple[float, str, bool]] = {}
    if not candidates:
        return results

    codex_bin = _find_codex_bin() if use_live_ai else None
    if not codex_bin:
        for c in candidates:
            cid = c["cand_id"]
            base_ai = c.get("db_ai_50_50")
            if base_ai is not None:
                results[cid] = (
                    float(base_ai),
                    c.get("db_ai_summary") or f"Verified DB 50/50 AI + stat physics ({c['physics_note']}).",
                    True,
                )
            else:
                results[cid] = (
                    6.0,
                    f"Unverified AI fallback ({c['physics_note']}).",
                    False,
                )
        return results

    schema = {
        "type": "object",
        "properties": {
            "ranked_props": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "cand_id": {"type": "string"},
                        "ai_ev_score": {
                            "type": "number",
                            "description": "0.0 to 10.0 EV & situational conviction rating (7.7+ = elite All-Stars-Align play; penalize any trap, injury promotion against Under, or bad matchup below 6.5).",
                        },
                        "rationale": {
                            "type": "string",
                            "description": "Concise 1-2 sentence synthesis covering matchup, pace/differential incentives, and any revenge/former-team/motivational angle.",
                        },
                    },
                    "required": ["cand_id", "ai_ev_score", "rationale"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["ranked_props"],
        "additionalProperties": False,
    }

    cand_lines = []
    for c in candidates:
        cand_lines.append(
            f"- cand_id={c['cand_id']}: {c['pick_text']} | Pikkit Over%={c['crowd_over_pct']:.1f}% ({c['crowd_picks']} slips) | "
            f"Odds: O {c['over_odds_am']:+d} / U {c['under_odds_am']:+d} | QuantScore={c['quant_score']:.2f}/10 | "
            f"StatPhysics: {c['physics_note']} | HumanCapper: {c['human_note']}"
        )

    prompt = (
        f"You are Betsy's #propawinnabaego 'All Stars Align' High-Precision Player Prop Ranker.\n"
        f"Game: {sport} — {away_team} @ {home_team} ({gdate_str})\n"
        f"Full-Game Market & Sharp Telemetry: {macro_summary}\n"
        f"Human Handicapper (VSiN / JD / Dr. Chao / Zach Cohen) Notes:\n{capper_notes or 'None recorded'}\n\n"
        f"Candidate Props to Rank:\n" + "\n".join(cand_lines) + "\n\n"
        f"BE STRICT AND SKEPTICAL — we only want near-lock 'All Stars Align' plays (score >= 7.70 ONLY when matchup, "
        f"usage/minutes, bookmaker juice, and pace ALL align cleanly; score <= 6.50 if any teammate injury inflates usage against an UNDER "
        f"or if the matchup/minutes are risky):\n"
        f"1. LINEUP / INJURY USAGE CHECK (CRITICAL FOR UNDERS): Verify via live search if a star teammate is OUT tonight, "
        f"which would spike this player's minutes/usage and bust an UNDER.\n"
        f"2. MOTIVATIONAL & HUMAN ANGLES: Check former-team revenge games, milestone chases, and beat-reporter rotation notes.\n"
        f"3. MATCHUP & FULL-GAME STAT PHYSICS: Check positional DvP, pace, blowout spread risk, and Full-Game Total RLM alignment."
    )

    try:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as sf:
            json.dump(schema, sf)
            schema_path = sf.name
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as of:
            out_path = of.name

        model = os.environ.get("PROPAWINNABAEGO_OPENAI_MODEL", "gpt-6-astra")
        cmd = [
            codex_bin,
            "exec",
            "-m",
            model,
            "-c",
            "model_reasoning_effort=medium",
            "-c",
            'web_search="live"',
            "--ephemeral",
            "--dangerously-bypass-approvals-and-sandbox",
            "--output-schema",
            schema_path,
            "-o",
            out_path,
        ]
        subprocess.run(
            cmd,
            input=prompt,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=65,
            check=False,
        )
        if Path(out_path).is_file():
            raw = Path(out_path).read_text(encoding="utf-8", errors="replace").strip()
            if raw:
                data = json.loads(raw)
                for item in data.get("ranked_props") or []:
                    cid = str(item.get("cand_id") or "")
                    sc = float(item.get("ai_ev_score") or 6.0)
                    rat = str(item.get("rationale") or "").strip()
                    if cid:
                        results[cid] = (min(10.0, max(0.0, round(sc, 2))), rat, True)
    except Exception as exc:
        print(f"[propawinnabaego] OpenAI medium ranker note: {exc}")
    finally:
        for p in (locals().get("schema_path"), locals().get("out_path")):
            if p and os.path.exists(p):
                try:
                    os.unlink(p)
                except Exception:
                    pass

    # Never fabricate high AI scores on missing/failed Codex responses
    for c in candidates:
        cid = c["cand_id"]
        if cid not in results:
            base_ai = c.get("db_ai_50_50")
            if base_ai is not None:
                results[cid] = (
                    float(base_ai),
                    c.get("db_ai_summary") or f"Verified DB 50/50 AI + stat physics ({c['physics_note']}).",
                    True,
                )
            else:
                results[cid] = (
                    6.0,
                    f"Codex unavailable; holding neutral AI score ({c['physics_note']}).",
                    False,
                )
    return results


def scan_live_propawinnabaego(
    min_minutes: int = 10,
    within_minutes: int = 35,
    consensus_threshold: float = 7.95,
    channel: str = DEFAULT_CHANNEL,
    use_live_ai: bool = True,
    dry_run: bool = False,
) -> int:
    """
    Scans games in the T-20m to T-30m pre-game window (`[min_minutes, within_minutes]`),
    evaluates the 3-Factor Consensus Score (`Quant + Stat Physics` + `Human Cappers` + `OpenAI Medium`),
    checks for `#goldmine-props` overlap (`🥇🟨 GOLD BAR`), and posts once per game to `#propawinnabaego`.
    """
    posted = 0
    with psycopg2.connect(DSN) as conn:
        ensure_goldmine_sent_table(conn)
        ensure_propawinnabaego_table(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT sports_data_id
                FROM sports.propawinnabaego_alerts
                WHERE sports_data_id IS NOT NULL
                  AND alert_key LIKE 'PW_GAME_%%'
                """
            )
            already_alerted_gids = {int(r[0]) for r in cur.fetchall() if r[0] is not None}

            # Load all Goldmine Prop keys (both already-inserted DB keys and live mathematical LOO matches)
            cur.execute(
                """
                SELECT alert_key
                FROM sports.goldmine_props_alerts
                WHERE alert_key LIKE 'PROP_%%'
                """
            )
            goldmine_prop_keys: Set[str] = {str(r[0]) for r in cur.fetchall() if r[0]}
            _, live_gm_cands_by_gid = evaluate_goldmine_candidates_for_window(
                cur, min_minutes=min_minutes, within_minutes=within_minutes
            )
            for gm_gid, gm_list in live_gm_cands_by_gid.items():
                for gm_c in gm_list:
                    goldmine_prop_keys.add(
                        make_goldmine_prop_key(
                            gm_gid,
                            gm_c.get("player_name") or gm_c["pick_text"],
                            gm_c.get("stat_type") or "",
                            gm_c["direction"],
                        )
                    )

            # Fetch all pre-game Pikkit prop markets for games starting in [min_minutes, within_minutes]
            cur.execute(
                """
                SELECT pm.id, pm.pk_event_id, UPPER(COALESCE(d.sport, pm.sport, '')) AS sp,
                       pm.player_name, pm.stat_type, pm.line_value, pm.market_display,
                       COALESCE(pm.paired_picks, 0) AS paired,
                       pm.over_pick_pct, pm.over_odds_am, pm.under_odds_am,
                       pm.dk_edge_pct, pm.score_openai, pm.score_claude, pm.score_50_50,
                       d.id AS gid, d.date, d.away_team, d.home_team,
                       d.lm_total_change_pk, d.cash_circa_t, d.close_total_pk, d.close_spread_pk
                FROM sports.pikkit_prop_markets pm
                JOIN sports.data d ON d.pk_id = pm.pk_event_id
                WHERE (d.is_final IS NOT TRUE OR d.is_final IS NULL)
                  AND d.start_time_confirmed IS TRUE
                  AND d.date BETWEEN (NOW() AT TIME ZONE 'America/New_York') + (%s || ' minutes')::interval
                                 AND (NOW() AT TIME ZONE 'America/New_York') + (%s || ' minutes')::interval
                ORDER BY COALESCE(pm.paired_picks, 0) DESC
                """,
                (str(min_minutes), str(within_minutes)),
            )
            pm_rows = cur.fetchall()

            # Group by game and compute active line bounds (Stale Lower-Line Guard)
            active_lines: Dict[Tuple[int, str, str], List[float]] = defaultdict(list)
            for r in pm_rows:
                gid = int(r[15])
                pname = (r[3] or "").lower().strip()
                stype = (r[4] or "").lower().strip()
                ln = r[5]
                paired = int(r[7] or 0)
                if ln is not None and paired >= 30:
                    active_lines[(gid, pname, stype)].append(float(ln))

            # Load respected human capper picks (VSiN respected cappers, JD, DrChao) for games in window
            from service_plays_filter import is_capper_allowed_for_ai_service_plays
            cur.execute(
                """
                SELECT p.sports_data_id, p.expert_name, p.pick_text, p.prop,
                       p.score_openai, p.score_claude, p.average_score, p.ai_summary
                FROM temp.picks p
                JOIN sports.data d ON d.id = p.sports_data_id
                WHERE d.date BETWEEN (NOW() AT TIME ZONE 'America/New_York') + (%s || ' minutes')::interval
                                 AND (NOW() AT TIME ZONE 'America/New_York') + (%s || ' minutes')::interval
                """,
                (str(min_minutes), str(within_minutes)),
            )
            cappers_by_gid: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
            for sd_id, exp, ptxt, is_p, s_oai, s_cld, s_avg, ai_sum in cur.fetchall():
                if sd_id is None:
                    continue
                exp_clean = (exp or "").strip().lower()
                if exp_clean in ("dk differential", "goldmine props", "propawinnabaego", "user_ai", "unknown expert"):
                    continue
                if exp_clean not in ("drchao", "jonathan davis", "jd") and not is_capper_allowed_for_ai_service_plays(exp or "", conn=conn):
                    continue
                cappers_by_gid[int(sd_id)].append({
                    "expert": exp or "VSiN",
                    "pick_text": ptxt or "",
                    "is_prop": bool(is_p),
                    "direction": _prop_direction(ptxt or ""),
                    "tokens": _norm_tokens(ptxt or ""),
                    "score_openai": float(s_oai) if s_oai is not None else None,
                    "score_claude": float(s_cld) if s_cld is not None else None,
                    "ai_summary": ai_sum,
                })

            games_meta: Dict[int, Dict[str, Any]] = {}
            prelim_by_gid: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
            seen_ps: Set[Tuple[int, str, str]] = set()

            for r in pm_rows:
                (
                    pm_id, pk_id, sp, p_name, st_type, ln, disp,
                    paired, ob_pct, o_am, u_am,
                    dk_edge, pm_oai, pm_cld, pm_s50,
                    gid, gdate, away_t, home_t,
                    lm_tot, c_circa_t, close_tot, close_sp,
                ) = r
                if gid in already_alerted_gids:
                    continue
                if ob_pct is None or o_am is None or u_am is None or ln is None:
                    continue

                ln_f = float(ln)
                if ln_f <= 0.5:
                    continue
                o_am_i = int(o_am)
                u_am_i = int(u_am)
                # True mainline filter: neither side worse than -135 or +110
                if o_am_i < -135 or u_am_i < -135 or o_am_i > 110 or u_am_i > 110:
                    continue

                paired_i = int(paired or 0)
                if paired_i < 32:
                    continue

                ob_f = float(ob_pct)
                p_clean = (p_name or "").lower().strip()
                st_clean = (st_type or "").lower().strip()
                p_key = (gid, p_clean, st_clean)
                if p_key in seen_ps:
                    continue
                lines_for_ps = active_lines.get(p_key, [ln_f])
                max_active_ln = max(lines_for_ps) if lines_for_ps else ln_f
                min_active_ln = min(lines_for_ps) if lines_for_ps else ln_f

                # Pre-check Factor 2: Trusted Human Handicapper Score (strict player match, no first-name collisions)
                direct_capper_dir: Optional[str] = None
                opposite_capper_conflict = False
                human_score = 6.3
                human_notes: List[str] = []
                db_ai_50 = float(pm_s50) if pm_s50 is not None else None
                db_ai_sum = None

                for cp in cappers_by_gid.get(gid, []):
                    if cp["is_prop"] and _player_matches_capper_pick(p_name or "", cp["pick_text"]):
                        direct_capper_dir = cp["direction"]
                        if cp["score_openai"] and cp["score_claude"]:
                            db_ai_50 = round(0.5 * cp["score_openai"] + 0.5 * cp["score_claude"], 2)
                        db_ai_sum = cp.get("ai_summary")

                tot_over_pressure = compute_full_game_total_pressure(lm_tot, c_circa_t)

                # Determine V3 All-Stars-Align candidate direction (eliminating 86%..93.5% Over dead zone & NHL Overs)
                cand_dir = None
                base_quant = 0.0
                if (
                    sp in ("NBA", "NHL", "MLB")
                    and -126 <= u_am_i <= -101
                    and o_am_i > -135
                    and (ln_f >= max_active_ln or ob_f >= 98.5)
                    and not (tot_over_pressure >= 2.5 and "rebound" not in st_clean and ob_f < 97.0)
                    and (
                        (
                            ((sp == "NBA" and ob_f >= 94.0 and paired_i >= 44) or (sp in ("NHL", "MLB") and ob_f >= 93.5 and paired_i >= 60))
                            and (o_am_i < u_am_i or st_clean == "threes" or (ob_f >= 96.0 and paired_i >= 52))
                        )
                        or (direct_capper_dir == "UNDER" and ob_f >= 91.5 and paired_i >= 38)
                    )
                ):
                    cand_dir = "UNDER"
                    base_quant = 7.45 + (ob_f - 93.5) * 0.24 + min(paired_i / 110.0, 0.65)
                    if o_am_i < u_am_i:
                        base_quant += 0.45  # Discounted Under price while 94%+ public hammers Over (80.8% historical hit rate!)
                    if st_clean == "threes":
                        base_quant += 0.30
                elif (
                    sp in ("NBA", "MLB")
                    and st_clean not in ("threes", "rebounds")
                    and ln_f >= 4.5
                    and -132 <= o_am_i <= -105
                    and -114 <= u_am_i <= 110
                    and o_am_i < u_am_i
                    and ln_f <= min_active_ln
                    and tot_over_pressure > -2.0
                    and (
                        (10.0 <= ob_f <= 28.0 and paired_i >= 32)
                        or (direct_capper_dir == "OVER" and ob_f <= 34.0 and paired_i >= 28)
                    )
                ):
                    cand_dir = "OVER"
                    pub_u = 100.0 - ob_f
                    base_quant = 7.50 + (pub_u - 72.0) * 0.10 + min(paired_i / 90.0, 0.60) + 0.35

                if not cand_dir:
                    continue

                # Finalize Factor 2 Human Capper alignment & hard-veto any opposite-side trusted capper
                for cp in cappers_by_gid.get(gid, []):
                    if cp["is_prop"] and _player_matches_capper_pick(p_name or "", cp["pick_text"]):
                        if cp["direction"] == cand_dir:
                            human_score = 9.2
                            human_notes.append(f"Trusted Capper `{cp['expert']}` ON `{cp['pick_text']}` (`+2.9`)")
                        else:
                            human_score = 2.0
                            opposite_capper_conflict = True
                            human_notes.append(f"Capper `{cp['expert']}` on OPPOSITE side (`{cp['pick_text']}`)")
                    elif not cp["is_prop"]:
                        if cp["direction"] == cand_dir and ("rebound" not in st_clean):
                            human_score = max(human_score, 7.2)
                            human_notes.append(f"`{cp['expert']}` on Full-Game `{cp['direction']}`")

                if opposite_capper_conflict:
                    continue

                # Apply Factor 1 Full-Game Macro Stat-Physics Adjustment
                phys_adj, phys_note = compute_stat_physics_adjustment(
                    sp, st_clean, cand_dir, lm_tot, c_circa_t, close_tot, close_sp
                )
                quant_score = min(9.8, max(3.0, round(base_quant + phys_adj, 2)))
                if quant_score < 7.45:
                    continue

                seen_ps.add(p_key)
                games_meta[gid] = {
                    "sport": sp, "gdate": gdate, "away_team": away_t, "home_team": home_t,
                    "lm_tot": lm_tot, "c_circa_t": c_circa_t, "close_tot": close_tot, "close_sp": close_sp,
                }
                stat_disp = (st_type or "").replace("_", " ")
                active_odds = u_am_i if cand_dir == "UNDER" else o_am_i
                pick_label = f"{p_name or disp} {cand_dir} {ln_f:g} {stat_disp} ({active_odds:+d})".strip()
                prop_key = make_goldmine_prop_key(gid, p_name or disp or "", st_type or "", cand_dir)

                prelim_by_gid[gid].append({
                    "cand_id": f"PM_{pm_id}",
                    "prop_key": prop_key,
                    "is_gold_bar": (prop_key in goldmine_prop_keys),
                    "direction": cand_dir,
                    "player_name": p_name or disp or "",
                    "stat_type": st_type or "",
                    "line_value": ln_f,
                    "over_odds_am": o_am_i,
                    "under_odds_am": u_am_i,
                    "pick_text": pick_label,
                    "crowd_over_pct": ob_f,
                    "crowd_picks": paired_i,
                    "quant_score": quant_score,
                    "physics_adj": phys_adj,
                    "physics_note": phys_note,
                    "human_score": round(human_score, 2),
                    "human_note": (" | ".join(human_notes) if human_notes else "No trusted capper conflict (6.3 neutral)"),
                    "db_ai_50_50": db_ai_50,
                    "db_ai_summary": db_ai_sum,
                    "prelim_rank": 0.65 * quant_score + 0.35 * human_score + (0.40 if prop_key in goldmine_prop_keys else 0.0),
                })

            # Process each game: run single batched codex-gpt-astra call on top 4 elite candidates & require All-Stars-Align
            for gid, cands in sorted(prelim_by_gid.items(), key=lambda kv: games_meta[kv[0]]["gdate"]):
                if not cands or gid in already_alerted_gids:
                    continue
                cands.sort(key=lambda c: c["prelim_rank"], reverse=True)
                top_cands = cands[:4]

                meta = games_meta[gid]
                sp = meta["sport"]
                gdate = meta["gdate"]
                away_t = meta["away_team"]
                home_t = meta["home_team"]
                lm_tot = meta["lm_tot"]
                c_circa_t = meta["c_circa_t"]
                close_tot = meta["close_tot"]
                close_sp = meta["close_sp"]

                macro_summary = (
                    f"Total={close_tot or 'N/A'}, Spread={close_sp or 'N/A'}, "
                    f"Total LM={f'{float(lm_tot):+.1f}%' if lm_tot is not None else '0.0%'}, "
                    f"Circa Total Cash={f'{float(c_circa_t):.0f}% Over' if c_circa_t is not None else 'N/A'}"
                )
                capper_ctx_lines = [
                    f"- {cp['expert']}: {cp['pick_text']}" for cp in cappers_by_gid.get(gid, [])
                ]
                jd_extra = load_jd_and_vsin_notes_for_teams(away_t, home_t)
                if jd_extra:
                    capper_ctx_lines.append(jd_extra)

                ai_map = query_openai_medium_prop_ranker(
                    sport=sp,
                    away_team=away_t,
                    home_team=home_t,
                    gdate_str=gdate.strftime("%Y-%m-%d %I:%M %p EST"),
                    macro_summary=macro_summary,
                    capper_notes="\n".join(capper_ctx_lines),
                    candidates=top_cands,
                    use_live_ai=use_live_ai,
                )

                qualifying: List[Dict[str, Any]] = []
                for c in top_cands:
                    ai_sc, ai_rat, ai_verified = ai_map.get(c["cand_id"], (6.0, c["physics_note"], False))
                    c["ai_score"] = round(float(ai_sc), 2)
                    c["ai_rationale"] = ai_rat
                    c["ai_verified"] = bool(ai_verified)
                    if not c["ai_verified"]:
                        continue

                    # 3-Factor All-Stars-Align Consensus Formula:
                    # 45% Quant+StatPhysics + 35% Verified codex-gpt-astra + 20% Trusted Human Capper
                    synergy = 0.35 if (c["quant_score"] >= 7.80 and c["ai_score"] >= 7.65 and c["human_score"] >= 6.3) else 0.0
                    consensus = round(
                        0.45 * c["quant_score"] + 0.35 * c["ai_score"] + 0.20 * c["human_score"] + synergy,
                        2,
                    )
                    c["consensus_score"] = consensus

                    passes_all_stars = (
                        (c["is_gold_bar"] and c["ai_score"] >= 7.45 and consensus >= 7.85)
                        or (c["human_score"] >= 9.0 and c["ai_score"] >= 7.45 and consensus >= 7.85)
                        or (c["quant_score"] >= 7.80 and c["ai_score"] >= 7.70 and consensus >= consensus_threshold)
                    )
                    if passes_all_stars:
                        qualifying.append(c)

                if not qualifying:
                    continue

                qualifying.sort(key=lambda c: (1 if c["is_gold_bar"] else 0, c["consensus_score"]), reverse=True)
                # Deduplicate to at most 1 prop per player and cap at top 2 All-Stars-Align snipers per game
                dedup_qual: List[Dict[str, Any]] = []
                seen_p: Set[str] = set()
                for q in qualifying:
                    p_norm = re.sub(r"[^a-z0-9]+", "", (q.get("player_name") or q["pick_text"]).lower())
                    if p_norm in seen_p:
                        continue
                    seen_p.add(p_norm)
                    dedup_qual.append(q)
                qualifying = dedup_qual[:2]
                msg_lines = [
                    f"🚌🌟 *#PROPAWINNABAEGO ALL-STARS-ALIGN ({sp}) — {away_t} @ {home_t} ({gdate.strftime('%I:%M %p EST').lstrip('0')})*",
                    f"• *Full-Game Macro & Stat Physics*: `{macro_summary}`",
                ]

                for idx, q in enumerate(qualifying, start=1):
                    gold_bar = "🥇🟨 *[GOLD BAR — ALSO IN `#GOLDMINE-PROPS`]* " if q["is_gold_bar"] else ""
                    dir_icon = "🪤" if q["direction"] == "UNDER" else "🚀"
                    pub_str = (
                        f"`{q['crowd_over_pct']:.1f}%` Public Over (`{q['crowd_picks']}` slips)"
                        if q["direction"] == "UNDER"
                        else f"`{100.0 - q['crowd_over_pct']:.1f}%` Public Under (`{q['crowd_picks']}` slips)"
                    )
                    msg_lines.append(
                        f"*{idx}. {gold_bar}{dir_icon} {q['pick_text']}* — *All-Stars Consensus: `{q['consensus_score']:.2f}/10`*\n"
                        f"   • *3-Factor Breakdown*: Quant+Physics `{q['quant_score']:.2f}` | Codex Astra `{q['ai_score']:.2f}` | Trusted Capper `{q['human_score']:.2f}`\n"
                        f"   • *Pikkit & Book Juice*: {pub_str} | Odds `O {q['over_odds_am']:+d} / U {q['under_odds_am']:+d}` | {q['physics_note']}\n"
                        f"   • *Matchup / Pace / Motivation*: {q['ai_rationale']}"
                    )

                msg_lines.append(f"• *Board Link*: https://betsy.gpt-bet.com/betsy/games/{gid}/")
                msg = "\n".join(msg_lines)
                print(msg)

                game_key = f"PW_GAME_{gid}"
                if post_to_slack(msg, channel=channel, dry_run=dry_run) and not dry_run:
                    top_q = qualifying[0]
                    cur.execute(
                        """
                        INSERT INTO sports.propawinnabaego_alerts (
                            alert_key, sports_data_id, sport, pick_text, direction,
                            consensus_score, quant_score, human_score, ai_score, is_gold_bar, ai_rationale
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (alert_key) DO NOTHING
                        """,
                        (
                            game_key,
                            gid,
                            sp,
                            " | ".join(x["pick_text"] for x in qualifying)[:480],
                            top_q["direction"],
                            top_q["consensus_score"],
                            top_q["quant_score"],
                            top_q["human_score"],
                            top_q["ai_score"],
                            any(x["is_gold_bar"] for x in qualifying),
                            top_q["ai_rationale"],
                        ),
                    )
                    from pikkit_props_store import upsert_qualifying_prop_to_temp_picks
                    for q in qualifying:
                        cur.execute(
                            """
                            INSERT INTO sports.propawinnabaego_alerts (
                                alert_key, sports_data_id, sport, pick_text, direction,
                                consensus_score, quant_score, human_score, ai_score, is_gold_bar, ai_rationale
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (alert_key) DO NOTHING
                            """,
                            (
                                f"PW_{q['prop_key']}",
                                gid,
                                sp,
                                q["pick_text"],
                                q["direction"],
                                q["consensus_score"],
                                q["quant_score"],
                                q["human_score"],
                                q["ai_score"],
                                q["is_gold_bar"],
                                q["ai_rationale"],
                            ),
                        )
                        try:
                            active_odds = q["under_odds_am"] if q["direction"] == "UNDER" else q["over_odds_am"]
                            rec_mid = upsert_qualifying_prop_to_temp_picks(
                                cur,
                                sports_data_id=gid,
                                sport=sp,
                                away_team=away_t,
                                home_team=home_t,
                                player_name=q.get("player_name") or "",
                                stat_canon=q.get("stat_type") or "other",
                                direction=q["direction"],
                                line_val=float(q["line_value"]),
                                odds_am=int(active_odds),
                                expert_name="Propawinnabaego",
                                prop_source="pikkit_fade",
                                pk_over_pct=q.get("crowd_over_pct"),
                                pk_total_picks=q.get("crowd_picks"),
                                score_openai=q.get("ai_score"),
                                score_50_50=q.get("consensus_score"),
                                ai_summary=q.get("ai_rationale"),
                            )
                            pm_id_str = str(q.get("cand_id") or "").replace("PM_", "")
                            if pm_id_str.isdigit():
                                cur.execute(
                                    """
                                    UPDATE sports.pikkit_prop_markets
                                    SET linked_mid = COALESCE(linked_mid, %s),
                                        score_openai = COALESCE(score_openai, %s),
                                        score_50_50 = COALESCE(score_50_50, %s)
                                    WHERE id = %s
                                    """,
                                    (rec_mid, q.get("ai_score"), q.get("consensus_score"), int(pm_id_str)),
                                )
                        except Exception as rec_exc:
                            print(f"[propawinnabaego] Note recording prop to temp.picks: {rec_exc}")
                    conn.commit()
                    already_alerted_gids.add(gid)
                    posted += 1

    return posted


def main() -> int:
    parser = argparse.ArgumentParser(description="Scan and post #propawinnabaego All-Stars-Align 3-Factor Consensus prop alerts.")
    parser.add_argument("--min-minutes", type=int, default=10, help="Minimum minutes before game start (default: 10)")
    parser.add_argument("--within-minutes", type=int, default=35, help="Maximum minutes before game start (default: 35)")
    parser.add_argument("--threshold", type=float, default=7.95, help="3-Factor All-Stars-Align Consensus threshold (default: 7.95)")
    parser.add_argument("--channel", default=DEFAULT_CHANNEL)
    parser.add_argument("--no-live-ai", action="store_true", help="Skip live Codex medium call and use DB/deterministic AI score")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    n = scan_live_propawinnabaego(
        min_minutes=args.min_minutes,
        within_minutes=args.within_minutes,
        consensus_threshold=args.threshold,
        channel=args.channel,
        use_live_ai=not args.no_live_ai,
        dry_run=args.dry_run,
    )
    print(f"[propawinnabaego] Posted {n} consolidated 3-factor game alert(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
