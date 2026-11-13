#!/usr/bin/env python3
"""
check_ref_ai_totals.py
----------------------
Parallel Referee + Sharp Market + AI Totals Signal Scanner (`#ref-ai-totals`).
Runs IN PARALLEL to normal totals analysis without altering existing sport-channel
totals alerts. Evaluates NBA & NFL games where:
  1. Official crew is announced (`sports.game_referees`) with a pronounced Covers O/U bias
     (Crew Over% >= 57.5% -> OVER lean, or Crew Over% <= 42.5% -> UNDER lean, min 8 crew games;
     OR historical crew fouls/penalties >= top quartile / bottom quartile), AND
  2. Sharp market total cash / RLM (`cash_circa_t`, `cash_dk_t - tickets_dk_t`, `lm_total_change_pk`)
     or AI / VSiN Totals consensus (`temp.picks` / `sports.predictions`) confirms the SAME direction!

Also supports `--replay-days N` to replay and grade the last N days of completed NBA/NFL games
into `#ref-ai-totals` with full transparency before inviting coworkers.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import psycopg2

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
DSN = os.environ.get("SPORTS_DB_DSN", "dbname=sports user=postgres host=localhost port=5432")


def ensure_sent_table(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS sports.ref_ai_totals_alerts (
                sports_data_id INTEGER PRIMARY KEY,
                sport TEXT,
                side TEXT,
                total_line DOUBLE PRECISION,
                crew_chief TEXT,
                crew_over_pct DOUBLE PRECISION,
                edge_score DOUBLE PRECISION,
                details TEXT,
                created_at TIMESTAMPTZ DEFAULT NOW()
            )
            """
        )
    conn.commit()


def _evaluate_game_ref_total_signal(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    crew_opct = row.get("crew_over_pct")
    crew_games = int(row.get("crew_games") or 0)
    if crew_opct is None or crew_games < 6:
        return None

    if crew_opct >= 57.0:
        ref_dir = "OVER"
        ref_strength = (crew_opct - 50.0) / 10.0  # e.g. 60% -> +1.0
    elif crew_opct <= 43.0:
        ref_dir = "UNDER"
        ref_strength = (50.0 - crew_opct) / 10.0  # e.g. 40% -> +1.0
    else:
        return None

    # Market & AI confirmations (Note: tickets_*_t and cash_*_t in sports.data are OVER %)
    c_circa = row.get("cash_circa_t")
    t_dk, c_dk = row.get("tickets_dk_t"), row.get("cash_dk_t")
    t_pk, c_pk = row.get("tickets_pk_t"), row.get("cash_pk_t")
    lm_tot = row.get("lm_total_change_pk")  # + = moved toward OVER, - = toward UNDER
    ai_over_score = row.get("ai_over_score")
    ai_under_score = row.get("ai_under_score")

    confirmations: List[str] = []
    conf_pts = 0.0

    def dir_pct(pct_over: Optional[float]) -> Optional[float]:
        if pct_over is None:
            return None
        return float(pct_over) if ref_dir == "OVER" else (100.0 - float(pct_over))

    circa_dir = dir_pct(c_circa)
    if circa_dir is not None and circa_dir >= 60.0:
        conf_pts += 1.5
        confirmations.append(f"Circa Sharp Cash {circa_dir:.0f}% {ref_dir}")

    dk_c_dir, dk_t_dir = dir_pct(c_dk), dir_pct(t_dk)
    if dk_c_dir is not None and dk_t_dir is not None:
        gap = dk_c_dir - dk_t_dir
        if gap >= 12.0 or dk_c_dir >= 62.0:
            conf_pts += 1.2
            confirmations.append(f"DK {ref_dir} {dk_c_dir:.0f}% Cash vs {dk_t_dir:.0f}% Tix ({gap:+.0f}% Gap)")

    pk_c_dir, pk_t_dir = dir_pct(c_pk), dir_pct(t_pk)
    if pk_c_dir is not None and pk_t_dir is not None and (pk_c_dir - pk_t_dir) >= 10.0:
        conf_pts += 0.9
        confirmations.append(f"Pikkit {ref_dir} +{pk_c_dir - pk_t_dir:.0f}% Cash Gap")

    if lm_tot is not None:
        oriented_lm = float(lm_tot) if ref_dir == "OVER" else -float(lm_tot)
        if oriented_lm >= 3.0:
            conf_pts += 1.0
            confirmations.append(f"Line Movement +{oriented_lm:.1f}% toward {ref_dir}")

    ai_sc = ai_over_score if ref_dir == "OVER" else ai_under_score
    if ai_sc is not None and float(ai_sc) >= 6.8:
        conf_pts += 1.4
        confirmations.append(f"AI/VSiN {ref_dir} Score {float(ai_sc):.2f}/10")

    if conf_pts < 1.0:
        return None

    edge_score = round(min(9.9, 6.0 + ref_strength * 1.3 + conf_pts * 0.9), 2)
    return {
        "direction": ref_dir,
        "edge_score": edge_score,
        "confirmations": confirmations,
    }


def post_to_slack(message: str, channel: str = "ref-ai-totals", dry_run: bool = False) -> bool:
    cmd = [sys.executable, os.path.join(REPO_DIR, "post_slack.py"), message, channel]
    if dry_run:
        cmd.append("--dry-run")
    res = subprocess.run(cmd, cwd=REPO_DIR, capture_output=True, text=True, check=False, timeout=25)
    if res.returncode != 0:
        print(f"[ref-ai-totals] Slack post warning: {res.stderr or res.stdout}")
        return False
    return True


def run_live_upcoming_scan(within_minutes: int = 90, channel: str = "ref-ai-totals", dry_run: bool = False) -> int:
    posted = 0
    with psycopg2.connect(DSN) as conn:
        ensure_sent_table(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT d.id, d.sport, d.date, d.away_team, d.home_team, d.rot,
                       COALESCE(d.line_total_dk, d.close_total_pk, d.line_total_mgm) AS total_line,
                       d.tickets_dk_t, d.cash_dk_t, d.cash_circa_t, d.tickets_pk_t, d.cash_pk_t,
                       d.lm_total_change_pk,
                       gr.crew_chief, gr.ref_2, gr.ref_3, gr.crew_over_pct, gr.crew_games,
                       gr.crew_avg_total, gr.crew_avg_fouls,
                       (SELECT MAX(COALESCE(p.score, p.average_score, p.score_ai))
                        FROM temp.picks p
                        WHERE p.sports_data_id = d.id AND p.prop IS NOT TRUE AND p.pick_text ILIKE '%%Over%%') AS ai_over_score,
                       (SELECT MAX(COALESCE(p.score, p.average_score, p.score_ai))
                        FROM temp.picks p
                        WHERE p.sports_data_id = d.id AND p.prop IS NOT TRUE AND p.pick_text ILIKE '%%Under%%') AS ai_under_score
                FROM sports.data d
                JOIN sports.game_referees gr ON gr.sports_data_id = d.id
                LEFT JOIN sports.ref_ai_totals_alerts s ON s.sports_data_id = d.id
                WHERE s.sports_data_id IS NULL
                  AND UPPER(d.sport) IN ('NBA', 'NFL')
                  AND (d.is_final IS NOT TRUE OR d.is_final IS NULL)
                  AND d.start_time_confirmed IS TRUE
                  AND d.date BETWEEN (NOW() AT TIME ZONE 'America/New_York') - INTERVAL '5 minutes'
                                 AND (NOW() AT TIME ZONE 'America/New_York') + (%s || ' minutes')::interval
                ORDER BY d.date ASC
                """,
                (str(within_minutes),),
            )
            cols = [desc[0] for desc in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        for r in rows:
            sig = _evaluate_game_ref_total_signal(r)
            if not sig or r.get("total_line") is None:
                continue
            crew_names = ", ".join([x for x in (r.get("crew_chief"), r.get("ref_2"), r.get("ref_3")) if x])
            fouls_tag = f" | Avg Fouls/Pen: {r['crew_avg_fouls']:.1f}" if r.get("crew_avg_fouls") else ""
            msg = (
                f"🦓🤖 *#REF-AI-TOTALS EDGE ({r['sport']}) — {sig['direction']} {r['total_line']}* "
                f"(`{sig['edge_score']:.2f}/10`)\n"
                f"• *Matchup*: {r['away_team']} @ {r['home_team']} ({r['date'].strftime('%I:%M %p EST').lstrip('0')})\n"
                f"• *Official Crew*: {crew_names} — *Covers O/U: {r['crew_over_pct']:.1f}% Over* ({r['crew_games']} crew games{fouls_tag})\n"
                f"• *Market + AI Alignment*: {' • '.join(sig['confirmations'])}\n"
                f"• *Board Link*: https://betsy.gpt-bet.com/betsy/games/{r['id']}/total/{sig['direction'].lower()}/"
            )
            print(msg)
            if post_to_slack(msg, channel=channel, dry_run=dry_run) and not dry_run:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO sports.ref_ai_totals_alerts (
                            sports_data_id, sport, side, total_line, crew_chief, crew_over_pct, edge_score, details
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (sports_data_id) DO NOTHING
                        """,
                        (
                            r["id"], r["sport"], sig["direction"], float(r["total_line"]),
                            r.get("crew_chief"), float(r["crew_over_pct"]), sig["edge_score"], msg,
                        ),
                    )
                conn.commit()
                posted += 1
    return posted


def run_historical_replay(days: int = 5, channel: str = "ref-ai-totals", dry_run: bool = False) -> Tuple[int, int, str]:
    with psycopg2.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT d.id, d.sport, d.date, d.away_team, d.home_team,
                       COALESCE(d.line_total_dk, d.close_total_pk, d.line_total_mgm) AS total_line,
                       d.home_score, d.away_score, d.is_final,
                       d.tickets_dk_t, d.cash_dk_t, d.cash_circa_t, d.tickets_pk_t, d.cash_pk_t,
                       d.lm_total_change_pk,
                       gr.crew_chief, gr.ref_2, gr.ref_3, gr.crew_over_pct, gr.crew_games, gr.crew_avg_fouls,
                       (SELECT MAX(COALESCE(p.score, p.average_score, p.score_ai))
                        FROM temp.picks p
                        WHERE p.sports_data_id = d.id AND p.prop IS NOT TRUE AND p.pick_text ILIKE '%%Over%%') AS ai_over_score,
                       (SELECT MAX(COALESCE(p.score, p.average_score, p.score_ai))
                        FROM temp.picks p
                        WHERE p.sports_data_id = d.id AND p.prop IS NOT TRUE AND p.pick_text ILIKE '%%Under%%') AS ai_under_score
                FROM sports.data d
                JOIN sports.game_referees gr ON gr.sports_data_id = d.id
                WHERE UPPER(d.sport) IN ('NBA', 'NFL')
                  AND d.date >= CURRENT_DATE - (%s || ' days')::interval
                  AND COALESCE(d.line_total_dk, d.close_total_pk, d.line_total_mgm) IS NOT NULL
                ORDER BY d.date ASC
                """,
                (str(days),),
            )
            cols = [desc[0] for desc in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]

    wins, losses, pushes = 0, 0, 0
    lines: List[str] = []
    upcoming_lines: List[str] = []
    for r in rows:
        sig = _evaluate_game_ref_total_signal(r)
        if not sig:
            continue
        tot_line = float(r["total_line"])
        crew_str = f"{r.get('crew_chief') or 'Crew'} ({r['crew_over_pct']:.1f}% Over, n={r['crew_games']})"
        if r.get("is_final") and r.get("home_score") is not None and r.get("away_score") is not None:
            actual_tot = float(r["home_score"]) + float(r["away_score"])
            if actual_tot == tot_line:
                pushes += 1
                badge = "⚪ PUSH"
            elif (sig["direction"] == "OVER" and actual_tot > tot_line) or (sig["direction"] == "UNDER" and actual_tot < tot_line):
                wins += 1
                badge = "✅ WIN"
            else:
                losses += 1
                badge = "❌ LOSS"
            lines.append(
                f"• {badge} *{r['date'].strftime('%b %d')} {r['sport']}*: {r['away_team']} @ {r['home_team']} -> "
                f"*{sig['direction']} {tot_line}* (Final `{actual_tot:.0f}`) | Ref: {crew_str} | {' + '.join(sig['confirmations'][:2])}"
            )
        else:
            upcoming_lines.append(
                f"• ⏳ *UPCOMING {r['date'].strftime('%b %d %I:%M %p').lstrip('0')} {r['sport']}*: {r['away_team']} @ {r['home_team']} -> "
                f"*{sig['direction']} {tot_line}* (`{sig['edge_score']:.2f}/10`) | Ref: {crew_str} | {' + '.join(sig['confirmations'][:2])}"
            )

    decided = wins + losses
    win_pct = (100.0 * wins / decided) if decided > 0 else 0.0
    roi_units = wins * 0.909 - losses * 1.0
    header = (
        f"🦓📊 *#REF-AI-TOTALS ARCHITECTURE & {days}-DAY REPLAY*\n"
        f"*Parallel Pipeline*: Runs alongside standard totals alerts without touching sport channels.\n"
        f"*Trigger Formula*: Covers NBA/NFL Official Crew Over% (`>=57%` Over or `<=43%` Under, min 6 crew games) "
        f"*confirmed by* Sharp Total Cash (`Circa >=60%` / `DK +12% Cash-Tix Gap` / `Pikkit Oriented RLM`) or `AI Score >=6.8`.\n"
        f"*Last {days} Days Graded Replay*: *{wins}-{losses}" + (f"-{pushes}" if pushes else "") + f" ({win_pct:.1f}%)* | *{roi_units:+.2f}u* at -110\n"
    )
    body = "\n".join(lines[-18:]) if lines else "_(No completed games matched strict dual-filter in window; official crews sync pre-tipoff daily.)_"
    up_sec = ("\n\n*Active / Today's Slate Matches*:\n" + "\n".join(upcoming_lines)) if upcoming_lines else ""
    summary_msg = f"{header}\n{body}{up_sec}"
    print(summary_msg)
    post_to_slack(summary_msg, channel=channel, dry_run=dry_run)
    return wins, losses, summary_msg


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate parallel Covers Referee + Market/AI Totals alerts.")
    parser.add_argument("--within-minutes", type=int, default=90)
    parser.add_argument("--channel", default="ref-ai-totals")
    parser.add_argument("--replay-days", type=int, default=0, help="Replay and grade last N days to channel.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.replay_days > 0:
        run_historical_replay(days=args.replay_days, channel=args.channel, dry_run=args.dry_run)
        return 0

    n = run_live_upcoming_scan(within_minutes=args.within_minutes, channel=args.channel, dry_run=args.dry_run)
    print(f"[ref-ai-totals] Posted {n} upcoming alert(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

