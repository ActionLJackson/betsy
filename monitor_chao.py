#!/usr/bin/env python3
"""
monitor_chao.py

Monitors Dr. Chao's official plays (expert_name='DrChao' in temp.picks):
1. Links any unlinked Dr. Chao picks to sports.data (via sicscore_picks.resolve_game_link)
   and backfills missing parent Slack thread timestamps (slack_message_id) from #sicscore.
2. Automatically runs each linked pick through the AI pick pipeline (run_pick_pipeline.py)
   to generate multi-model AI scores (including Gemini 4 Argon) and summary nuggets (ai_summary).
3. Posts each pick's Block Kit alert card into #sicscore in the THREAD of Dr. Chao's picks post.
4. At the end of all the alerts, ranks the picks from best to worst and notates:
   - Gemini 4 Argon's score (and overall AI consensus score) for each play,
   - Whether it matches the sharp cash-tickets direction for most data sources (DK, Circa, Pikkit, SBD, PlayerProps),
   - Whether it shows any other positive signs like RLM (Reverse Line Movement) or LM (Line Movement) in that direction.
5. Posts this ranked summary at the bottom of the Dr. Chao picks thread in #sicscore
   AND posts a copy in #betsy entitled:
   "Dr. Chao & Betsy's best bets of the day, (subject to change if latest min info comes in)"
"""

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2

REPO_DIR = Path(__file__).resolve().parent
DJANGO_DIR = REPO_DIR / "django"
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))
if str(DJANGO_DIR) not in sys.path:
    sys.path.insert(0, str(DJANGO_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")
os.environ["VSIN_CRON_ENABLED"] = "0"
os.environ["RUN_ALL_CRON"] = "0"

DB_DSN = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
STATE_FILE = REPO_DIR / "sent_chao_pick_alerts.json"
SICSCORE_CHANNEL = "sicscore"
SICSCORE_CHANNEL_ID = "C0BTU54LMME"
BETSY_CHANNEL = "betsy"
BETSY_CHANNEL_ID = "CJ6HJ8GAD"


def load_state() -> dict:
    if STATE_FILE.is_file():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[monitor_chao] Warning reading {STATE_FILE}: {exc}")
    return {"pick_alerts": {}, "thread_summaries": {}, "betsy_summaries": {}}


def save_state(state: dict) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    except Exception as exc:
        print(f"[monitor_chao] Warning saving {STATE_FILE}: {exc}")


def extract_stars_label(pick_text: str) -> tuple[int, str]:
    m = re.search(r"\[\s*(\d+)\s*Stars?\s*\]", pick_text or "", re.IGNORECASE)
    if m:
        n = int(m.group(1))
        return n, f"{n} {'Star' if n == 1 else 'Stars'}"
    return 1, "1 Star"


def is_pick_analysis_valid(pick_row: dict) -> bool:
    """
    Returns True if the pick row already has valid, pick-specific AI analysis
    (including score_gemini and ai_summary) and is not a prop polluted by a full-game snapshot.
    """
    if pick_row.get("score_gemini") is None:
        return False
    summary = (pick_row.get("ai_summary") or "").strip()
    if not summary:
        return False

    gem_text = (pick_row.get("prediction_gemini_text") or "").strip()
    first_line = gem_text.splitlines()[0] if gem_text else ""
    pick_text = (pick_row.get("pick_text") or "").strip()

    if pick_row.get("prop"):
        # Extract player name before '(' or 'O'/'U'
        m_player = re.match(r"^([A-Za-z.\s'-]+?)\s*(?:\(|[OU]\d|Over|Under)", pick_text, re.IGNORECASE)
        if m_player:
            parts = [w for w in m_player.group(1).strip().split() if len(w) >= 3]
            if parts:
                last_name = parts[-1].lower()
                if last_name not in first_line.lower() and last_name not in summary.lower():
                    return False
        # Also reject if first_line is clearly a standard full-game snapshot header (" - ... Spread ===*" or "Total ===*")
        if re.search(r"-\s+[^=]+(?:Spread|Total|Moneyline)\s*===\*$", first_line, re.IGNORECASE):
            return False
    return True


def resolve_missing_links_and_threads(cur, target_date: str | None = None) -> None:
    """
    Links any unlinked DrChao picks to sports.data and backfills missing slack_message_id
    by inspecting #sicscore (C0BTU54LMME) history.
    """
    from sicscore_picks import resolve_game_link

    if target_date:
        cur.execute(
            """
            SELECT mid, vsingameid, sport, pick_text, prop, sports_data_id, slack_message_id, created_at
            FROM temp.picks
            WHERE expert_name = 'DrChao'
              AND (created_at::date = %s::date OR created_at::date = %s::date + INTERVAL '1 day')
            ORDER BY created_at ASC
            """,
            (target_date, target_date),
        )
    else:
        cur.execute(
            """
            SELECT mid, vsingameid, sport, pick_text, prop, sports_data_id, slack_message_id, created_at
            FROM temp.picks
            WHERE expert_name = 'DrChao'
              AND created_at >= NOW() - INTERVAL '3 days'
            ORDER BY created_at ASC
            """
        )
    rows = cur.fetchall()
    if not rows:
        return

    # 1. Resolve missing sports_data_id links
    for mid, vsingameid, sport, pick_text, prop, sd_id, slack_ts, created_at in rows:
        if not sd_id or sd_id == 0:
            ref_date = target_date or (created_at.strftime("%Y-%m-%d") if created_at else None)
            new_sd_id = resolve_game_link(cur, (sport or "NBA").upper(), pick_text, target_date=ref_date)
            if new_sd_id and new_sd_id > 0:
                cur.execute("UPDATE temp.picks SET sports_data_id = %s WHERE mid = %s", (new_sd_id, mid))
                print(f"[monitor_chao] Linked DrChao pick mid={mid} ('{pick_text}') -> sports.data id={new_sd_id}")

    # 2. Resolve missing slack_message_id from #sicscore history if needed
    missing_ts_rows = [r for r in rows if not r[6]]
    if missing_ts_rows:
        try:
            from backfill_slack_claude_scores import get_slack_client
            client = get_slack_client(SICSCORE_CHANNEL_ID)
            if client:
                resp = client.conversations_history(channel=SICSCORE_CHANNEL_ID, limit=50)
                messages = resp.get("messages", [])
                for mid, vsingameid, sport, pick_text, prop, sd_id, slack_ts, created_at in missing_ts_rows:
                    sport_up = (sport or "").upper()
                    core_pick = re.sub(r"\s*\[.*?\]\s*$", "", pick_text or "").strip()
                    matched_ts = None
                    for m in messages:
                        txt = m.get("text") or ""
                        if f"[SIC Picks - {sport_up}]" in txt and core_pick[:18].lower() in txt.lower():
                            matched_ts = float(m["ts"])
                            break
                    if not matched_ts:
                        for m in messages:
                            txt = m.get("text") or ""
                            if f"[SIC Picks - {sport_up}]" in txt:
                                matched_ts = float(m["ts"])
                                break
                    if matched_ts:
                        cur.execute("UPDATE temp.picks SET slack_message_id = %s WHERE mid = %s", (matched_ts, mid))
                        print(f"[monitor_chao] Backfilled slack_message_id={matched_ts:.6f} for mid={mid}")
        except Exception as exc:
            print(f"[monitor_chao] Warning looking up #sicscore thread timestamps: {exc}")


def fetch_chao_picks_with_games(cur, target_date: str | None = None) -> list[dict]:
    """
    Fetches linked DrChao picks along with their sports.data context and splits_features.
    """
    from splits_helper import CONTEXT_COLUMNS, row_to_context

    date_filter_sql = "AND (d.date::date = %s::date OR p.created_at::date = %s::date)" if target_date else "AND p.created_at >= NOW() - INTERVAL '2 days'"
    params = (target_date, target_date) if target_date else ()

    cur.execute(
        f"""
        SELECT p.mid, p.vsingameid, p.sport, p.pick_text, p.prop, p.sports_data_id,
               p.slack_message_id, p.score_openai, p.score_gemini, p.score_gpt_oss,
               p.score_claude, p.average_score, p.ai_summary,
               p.prediction_openai_text, p.prediction_gemini_text,
               p.prediction_gpt_oss_text, p.prediction_claude_text,
               p.created_at
        FROM temp.picks p
        JOIN sports.data d ON p.sports_data_id = d.id
        WHERE p.expert_name = 'DrChao'
          AND p.sports_data_id IS NOT NULL
          AND p.sports_data_id > 0
          {date_filter_sql}
        ORDER BY p.created_at ASC, p.mid ASC
        """,
        params,
    )
    pick_rows = cur.fetchall()
    if not pick_rows:
        return []

    pick_cols = [
        "mid", "vsingameid", "sport", "pick_text", "prop", "sports_data_id",
        "slack_message_id", "score_openai", "score_gemini", "score_gpt_oss",
        "score_claude", "average_score", "ai_summary",
        "prediction_openai_text", "prediction_gemini_text",
        "prediction_gpt_oss_text", "prediction_claude_text",
        "created_at",
    ]

    results = []
    q_cols = ", ".join(CONTEXT_COLUMNS)
    for r in pick_rows:
        item = dict(zip(pick_cols, r))
        cur.execute(f"SELECT {q_cols} FROM sports.data WHERE id = %s", (item["sports_data_id"],))
        g_row = cur.fetchone()
        item["game"] = row_to_context(g_row) if g_row else {}

        # Also fetch rot and splits_features if available
        cur.execute("SELECT rot FROM sports.data WHERE id = %s", (item["sports_data_id"],))
        rot_row = cur.fetchone()
        item["rot"] = rot_row[0] if rot_row else None

        cur.execute(
            """
            SELECT rlm_force_sp, rlm_force_ml, rlm_force_tot, is_steam_move_sp,
                   whale_flip_sp, whale_flip_ml, whale_flip_tot
            FROM sports.splits_features
            WHERE game_id = %s
            """,
            (item["sports_data_id"],),
        )
        sf_row = cur.fetchone()
        if sf_row:
            item["splits_features"] = {
                "rlm_force_sp": sf_row[0],
                "rlm_force_ml": sf_row[1],
                "rlm_force_tot": sf_row[2],
                "is_steam_move_sp": sf_row[3],
                "whale_flip_sp": sf_row[4],
                "whale_flip_ml": sf_row[5],
                "whale_flip_tot": sf_row[6],
            }
        else:
            item["splits_features"] = {}

        results.append(item)
    return results


def run_pipeline_for_pick(pick_item: dict, providers: str = "openai,gemini,gpt_oss", dry_run: bool = False) -> bool:
    """
    Executes run_pick_pipeline.py for a linked Dr. Chao pick so it receives multi-model
    AI scores (OpenAI, Gemini 4 Argon, GPT-OSS) and Gemini summary nuggets (ai_summary).
    """
    mid = pick_item["mid"]
    sd_id = pick_item["sports_data_id"]
    sport = pick_item["sport"] or "NBA"
    pick_text = pick_item["pick_text"]
    vsingameid = pick_item["vsingameid"] or f"{sport}_{mid}"
    game = pick_item.get("game") or {}
    away = game.get("away_team") or ""
    home = game.get("home_team") or ""
    game_date = str(game.get("date") or "")[:10] or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    # Pass matchup context in the prompt description if not already in pick_text
    enriched_pick = pick_text
    if away and home and away.lower() not in pick_text.lower() and home.lower() not in pick_text.lower():
        enriched_pick = f"{pick_text} ({away} @ {home})"

    print(f"\n🤖 [monitor_chao] Running AI pick pipeline for mid={mid} (sports.data id={sd_id}): {enriched_pick}")
    if dry_run:
        print(f"[monitor_chao] Dry-run: would run run_pick_pipeline.py for mid={mid}")
        return True

    cmd = [
        sys.executable,
        str(REPO_DIR / "run_pick_pipeline.py"),
        "--pick", enriched_pick,
        "--expert", "DrChao",
        "--game-id", vsingameid,
        "--mid", str(mid),
        "--sports-data-id", str(sd_id),
        "--date", game_date,
        "--sport", sport,
        "--providers", providers,
        "--skip-slack",
        "--overwrite-scores",
        "--max-age", "864000",
    ]
    res = subprocess.run(cmd, cwd=str(REPO_DIR), check=False)
    # Restore canonical pick_text in temp.picks so UI displays clean pick_text
    try:
        conn = psycopg2.connect(DB_DSN)
        conn.autocommit = True
        with conn.cursor() as c:
            c.execute("UPDATE temp.picks SET pick_text = %s WHERE mid = %s", (pick_text, mid))
        conn.close()
    except Exception:
        pass
    return res.returncode == 0


def evaluate_market_alignment(pick_item: dict) -> dict:
    """
    Evaluates whether a Dr. Chao pick matches the sharp cash-tickets direction
    across most data sources (DraftKings, Circa, Pikkit, SBD, PlayerProps) and
    identifies positive RLM (Reverse Line Movement) or LM (Line Movement) signals.
    """
    from splits_helper import inverse_percentage, split_values

    game = pick_item.get("game") or {}
    pick_text = (pick_item.get("pick_text") or "").strip()
    is_prop = bool(pick_item.get("prop"))
    home = (game.get("home_team") or "").strip()
    away = (game.get("away_team") or "").strip()

    # Away spread splits (tickets, cash, gap = cash - tickets on AWAY)
    raw_spread_sources = [
        ("DK", split_values(game.get("tickets_dk"), game.get("cash_dk"))),
        ("Circa", split_values(game.get("tickets_circa"), game.get("cash_circa"))),
        ("PK", split_values(inverse_percentage(game.get("tickets_pk")), inverse_percentage(game.get("cash_pk")))),
        ("SBD", split_values(game.get("tickets_sbd"), game.get("cash_sbd"))),
        ("PP", split_values(game.get("tickets_pp"), game.get("cash_pp"))),
    ]
    # Over total splits (tickets, cash, gap = cash - tickets on OVER)
    raw_total_sources = [
        ("DK", split_values(game.get("tickets_dk_t"), game.get("cash_dk_t"))),
        ("Circa", split_values(game.get("tickets_circa_t"), game.get("cash_circa_t"))),
        ("PK", split_values(game.get("tickets_pk_t"), game.get("cash_pk_t"))),
        ("SBD", split_values(game.get("tickets_sbd_t"), game.get("cash_sbd_t"))),
        ("PP", split_values(game.get("tickets_pp_t"), game.get("cash_pp_t"))),
    ]

    # Determine pick's team and direction
    pt_lower = pick_text.lower()
    is_over_prop = bool(re.search(r"\b(?:o\d+(?:\.\d+)?|over\s+\d+)", pt_lower))
    is_under_prop = bool(re.search(r"\b(?:u\d+(?:\.\d+)?|under\s+\d+)", pt_lower))

    # Determine which team the pick/player belongs to
    team_side = "home"  # 'home' or 'away'
    if away and away.lower() in pt_lower:
        team_side = "away"
    elif home and home.lower() in pt_lower:
        team_side = "home"
    else:
        for tok in away.lower().split():
            if len(tok) >= 4 and tok in pt_lower:
                team_side = "away"
                break
        for tok in home.lower().split():
            if len(tok) >= 4 and tok in pt_lower:
                team_side = "home"
                break

    def compute_directional_stats(sources, favor_positive_away_or_over: bool):
        active = []
        matching = []
        gaps = []
        tickets_list = []
        cashes_list = []
        for name, tup in sources:
            if tup is None:
                continue
            t_raw, c_raw, g_raw = tup
            if favor_positive_away_or_over:
                t_dir, c_dir, g_dir = float(t_raw), float(c_raw), float(g_raw)
            else:
                t_dir, c_dir, g_dir = 100.0 - float(t_raw), 100.0 - float(c_raw), -float(g_raw)
            active.append((name, t_dir, c_dir, g_dir))
            gaps.append(g_dir)
            tickets_list.append(t_dir)
            cashes_list.append(c_dir)
            if g_dir > 0:
                matching.append((name, g_dir))
        matching.sort(key=lambda x: x[1], reverse=True)
        return {
            "active_count": len(active),
            "match_count": len(matching),
            "combined_gap": round(sum(gaps), 1) if gaps else 0.0,
            "avg_tickets": round(sum(tickets_list) / len(tickets_list), 1) if tickets_list else None,
            "avg_cash": round(sum(cashes_list) / len(cashes_list), 1) if cashes_list else None,
            "top_sources": [f"{n} {g:+.0f}%" for n, g in matching[:3]],
            "matches_majority": len(active) > 0 and (len(matching) > len(active) / 2.0 or (len(matching) >= 2 and sum(gaps) >= 15.0)),
        }

    lm_sp = game.get("lm_spread_change_pk")
    lm_tot = game.get("lm_total_change_pk")
    lm_ml = game.get("lm_ml_change_pk")
    sf = pick_item.get("splits_features") or {}

    positive_signs = []
    if not is_prop:
        # Side or Total pick
        if is_over_prop or is_under_prop:
            favor_over = is_over_prop
            primary_stats = compute_directional_stats(raw_total_sources, favor_positive_away_or_over=favor_over)
            dir_label = "Total OVER" if favor_over else "Total UNDER"
            if lm_tot is not None:
                lm_f = float(lm_tot)
                if (favor_over and lm_f > 0) or (not favor_over and lm_f < 0):
                    positive_signs.append(f"Total LM {lm_f:+.1f}% toward {dir_label.split()[-1]}")
                    if primary_stats["avg_tickets"] is not None and primary_stats["avg_tickets"] < 50.0:
                        positive_signs.append(f"Total RLM (only {primary_stats['avg_tickets']:.0f}% public tickets)")
        else:
            favor_away = (team_side == "away")
            primary_stats = compute_directional_stats(raw_spread_sources, favor_positive_away_or_over=favor_away)
            team_name = away if favor_away else home
            dir_label = f"{team_name} Spread"
            if lm_sp is not None:
                lm_f = float(lm_sp)
                if (not favor_away and lm_f > 0) or (favor_away and lm_f < 0):
                    positive_signs.append(f"Spread LM ({lm_f:+.1f}% toward {team_name})")
                    if primary_stats["avg_tickets"] is not None and primary_stats["avg_tickets"] < 50.0:
                        positive_signs.append(f"Spread RLM ({primary_stats['avg_tickets']:.0f}% tickets vs line move)")
            if lm_ml is not None:
                ml_f = float(lm_ml)
                if (not favor_away and ml_f > 0) or (favor_away and ml_f < 0):
                    positive_signs.append(f"ML LM ({ml_f:+.1f}% toward {team_name})")
        secondary_stats = None
    else:
        # Player Prop: evaluate correlated Game Total direction + Team Side direction
        favor_over = is_over_prop
        tot_stats = compute_directional_stats(raw_total_sources, favor_positive_away_or_over=favor_over)
        # For Over prop, player's team scoring/covering correlates positively; for Under prop, opponent defense/under script correlates
        favor_away_side = (team_side == "away") if favor_over else (team_side == "home")
        side_stats = compute_directional_stats(raw_spread_sources, favor_positive_away_or_over=favor_away_side)

        tot_word = "OVER" if favor_over else "UNDER"
        side_team = (away if team_side == "away" else home) if favor_over else (home if team_side == "away" else away)
        side_word = f"{side_team} side"

        # Choose the stronger correlated market as primary, while reporting both
        primary_stats = tot_stats
        secondary_stats = side_stats
        dir_label = f"Game Total {tot_word}"
        sec_label = side_word

        if lm_tot is not None:
            lm_f = float(lm_tot)
            if (favor_over and lm_f > 0) or (not favor_over and lm_f < 0):
                positive_signs.append(f"Total LM ({lm_f:+.1f}% toward {tot_word})")
                if tot_stats["avg_tickets"] is not None and tot_stats["avg_tickets"] < 50.0:
                    positive_signs.append(f"Total RLM (only {tot_stats['avg_tickets']:.0f}% {tot_word} tickets)")
        if lm_sp is not None:
            sp_f = float(lm_sp)
            if (not favor_away_side and sp_f > 0) or (favor_away_side and sp_f < 0):
                positive_signs.append(f"Side LM ({sp_f:+.1f}% toward {side_team})")
                if side_stats["avg_tickets"] is not None and side_stats["avg_tickets"] < 50.0:
                    positive_signs.append(f"Side RLM (only {side_stats['avg_tickets']:.0f}% tickets on {side_team})")
        if favor_over and lm_ml is not None:
            ml_f = float(lm_ml)
            player_team = away if team_side == "away" else home
            if (team_side == "home" and ml_f > 0) or (team_side == "away" and ml_f < 0):
                positive_signs.append(f"ML LM ({ml_f:+.1f}% toward {player_team})")

    if sf.get("rlm_force_sp") and abs(float(sf["rlm_force_sp"])) >= 5.0:
        positive_signs.append(f"Microstructure RLM Force ({float(sf['rlm_force_sp']):+.1f})")

    matches_most = primary_stats["matches_majority"] or (
        bool(secondary_stats) and secondary_stats["matches_majority"] and primary_stats["match_count"] >= 2
    )

    # Build human-readable summary strings
    top_src_str = ", ".join(primary_stats["top_sources"]) if primary_stats["top_sources"] else "none"
    if not is_prop:
        verdict_icon = "✅ YES" if primary_stats["matches_majority"] else "❌ NO"
        sharp_dir_summary = (
            f"{verdict_icon} — {primary_stats['match_count']}/{primary_stats['active_count']} sources favor {dir_label} "
            f"(Combined gap: {primary_stats['combined_gap']:+.1f}%; {top_src_str})"
        )
    else:
        tot_ok = primary_stats["matches_majority"]
        side_ok = secondary_stats["matches_majority"] if secondary_stats else False
        if tot_ok and side_ok:
            verdict_icon = "✅ YES (Both Total & Side)"
        elif tot_ok:
            verdict_icon = "✅ YES (Game Total)"
        elif side_ok:
            verdict_icon = "⚠️ PARTIAL (Team Side only; Total opposes)"
        else:
            verdict_icon = "❌ NO"
        sec_top = ", ".join(secondary_stats["top_sources"]) if (secondary_stats and secondary_stats["top_sources"]) else "none"
        sharp_dir_summary = (
            f"{verdict_icon} — {dir_label}: {primary_stats['match_count']}/{primary_stats['active_count']} sources "
            f"({primary_stats['combined_gap']:+.1f}% gap; {top_src_str}) | "
            f"{sec_label}: {secondary_stats['match_count']}/{secondary_stats['active_count']} sources "
            f"({secondary_stats['combined_gap']:+.1f}% gap; {sec_top})"
        )

    lm_rlm_summary = " | ".join(positive_signs) if positive_signs else "None (line movement opposes or flat)"

    return {
        "matches_most": matches_most,
        "primary_match_count": primary_stats["match_count"],
        "primary_active_count": primary_stats["active_count"],
        "primary_combined_gap": primary_stats["combined_gap"],
        "secondary_match_count": secondary_stats["match_count"] if secondary_stats else 0,
        "secondary_combined_gap": secondary_stats["combined_gap"] if secondary_stats else 0.0,
        "has_positive_lm_rlm": bool(positive_signs),
        "positive_signs_count": len(positive_signs),
        "sharp_dir_summary": sharp_dir_summary,
        "lm_rlm_summary": lm_rlm_summary,
    }


def build_chao_pick_alert_message(pick_item: dict, alignment: dict, base_url: str = "https://betsy.gpt-bet.com") -> str:
    """
    Formats a single linked Dr. Chao pick as a Betsy Block Kit alert payload string
    for `post_slack.py --alert --reply-to <thread_ts> <msg> sicscore`.
    """
    game = pick_item.get("game") or {}
    sport = (pick_item.get("sport") or game.get("sport") or "NBA").upper()
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
    rot = pick_item.get("rot") or ""
    g_date = game.get("date")
    time_lbl = ""
    if isinstance(g_date, dt.datetime):
        time_lbl = g_date.strftime("%I:%M %p ET").lstrip("0")
    elif g_date:
        time_lbl = str(g_date)

    pick_text = (pick_item.get("pick_text") or "").strip()
    stars_num, stars_str = extract_stars_label(pick_text)
    clean_play = re.sub(r"\s*\[\s*\d+\s*Stars?\s*\]\s*$", "", pick_text, flags=re.IGNORECASE).strip()

    instruction = f"Take {clean_play} in {away} @ {home}"
    rot_str = f"rotation number: {rot}" if rot else ""

    pk_vol = float(game.get("total_wagered_pk") or 0.0)
    vol_str = f"volume: ${pk_vol:,.0f}" if pk_vol > 0 else ""

    lm_parts = []
    if game.get("lm_spread_change_pk") is not None:
        lm_parts.append(f"Spread {float(game['lm_spread_change_pk']):+g}%")
    if game.get("lm_total_change_pk") is not None:
        lm_parts.append(f"Total {float(game['lm_total_change_pk']):+g}%")
    if game.get("lm_ml_change_pk") is not None:
        lm_parts.append(f"ML {float(game['lm_ml_change_pk']):+g}%")
    pk_move_str = " | ".join(lm_parts)

    gem_score = pick_item.get("score_gemini")
    avg_score = pick_item.get("average_score")
    openai_score = pick_item.get("score_openai")
    oss_score = pick_item.get("score_gpt_oss")

    model_breakdown = []
    if gem_score is not None:
        model_breakdown.append(f"Gemini 4 Argon: {float(gem_score):.1f}/10")
    if openai_score is not None:
        model_breakdown.append(f"OpenAI: {float(openai_score):.1f}/10")
    if oss_score is not None:
        model_breakdown.append(f"GPT-OSS: {float(oss_score):.1f}/10")

    score_display = f"{float(avg_score):.1f}/10" if avg_score is not None else (
        f"{float(gem_score):.1f}/10" if gem_score is not None else ""
    )
    if gem_score is not None and avg_score is not None:
        score_display = f"{float(avg_score):.1f}/10 (Gemini 4 Argon: {float(gem_score):.1f}/10)"

    analysis_url = f"{base_url}/betsy/vsin/{pick_item['mid']}/analysis/"
    if not pick_item.get("prop"):
        try:
            import django
            django.setup()
            from sports.models import GameAnalysisSnapshot
            snap = (
                GameAnalysisSnapshot.objects.filter(sports_data_id=pick_item["sports_data_id"])
                .order_by("-created_at")
                .first()
            )
            if snap:
                analysis_url = f"{base_url}/betsy/analysis/{snap.pk}"
        except Exception:
            pass

    head_parts = ["🏥 DR. CHAO OFFICIAL PLAY:"]
    if time_lbl:
        head_parts.append(time_lbl)
    if sport:
        head_parts.append(sport)
    head_parts.append(instruction)
    if rot_str:
        head_parts.append(rot_str)

    msg_parts = [
        " ".join(head_parts).strip(),
        f"threshold: Dr. Chao ({stars_str}) | {' | '.join(model_breakdown) if model_breakdown else 'AI Pipeline'}",
        f"comments: Sharp Cash-Tickets Match: {alignment['sharp_dir_summary']} | LM/RLM: {alignment['lm_rlm_summary']}",
        f"matchup: {away} @ {home}",
    ]
    if vol_str:
        msg_parts.append(vol_str)
    if pk_move_str:
        msg_parts.append(f"pk_move: {pk_move_str}")
    if score_display:
        msg_parts.append(f"ai_score: {score_display}")
    if pick_item.get("ai_summary"):
        msg_parts.append(f"ai_summary: {pick_item['ai_summary'].strip()}")
    if analysis_url:
        msg_parts.append(f"url: {analysis_url}")

    return "\n".join(msg_parts)


def compute_rank_key(pick_item: dict) -> tuple:
    """
    Computes a composite sort key to rank Dr. Chao's picks from Best to Worst:
    Prioritizes Gemini 4 Argon score, AI consensus average score, sharp cash-tickets
    source majority match, positive RLM/LM confirmation, and Dr. Chao star rating.
    """
    gem = float(pick_item.get("score_gemini") or 0.0)
    avg = float(pick_item.get("average_score") or gem)
    align = pick_item.get("alignment") or {}
    matches_most = 1.0 if align.get("matches_most") else 0.0
    has_lm_rlm = 1.0 if align.get("has_positive_lm_rlm") else 0.0
    stars_num, _ = extract_stars_label(pick_item.get("pick_text") or "")

    # Composite rank score centered on Gemini 4 Argon + AI consensus + market confirmation
    composite = (
        gem * 0.55
        + avg * 0.30
        + matches_most * 0.75
        + has_lm_rlm * 0.40
        + (stars_num - 1) * 0.25
    )
    return (
        round(composite, 3),
        gem,
        avg,
        matches_most,
        align.get("primary_combined_gap", 0.0),
    )


def format_ranked_summary_message(
    picks: list[dict],
    date_label: str,
    for_betsy_channel: bool = False,
) -> str:
    """
    Formats the ranked Best-to-Worst summary of Dr. Chao's plays, noting:
    1. Gemini 4 Argon's score (and AI Consensus Avg) for each play,
    2. Whether it matches the sharp cash-tickets direction for most data sources,
    3. Whether it shows positive RLM or LM in that direction.
    """
    ranked = sorted(picks, key=compute_rank_key, reverse=True)

    lines = []
    if for_betsy_channel:
        lines.append("🏥 *Dr. Chao & Betsy's best bets of the day, (subject to change if latest min info comes in)*")
        lines.append(f"📅 _Slate Date: {date_label} | Ranked Best (#1) to Worst (#{len(ranked)}) by Gemini 4 Argon + Sharp Market Splits & RLM/LM_")
    else:
        lines.append("🏥 *Dr. Chao & Betsy's Best Bets Ranking — Best to Worst*")
        lines.append(f"📅 _Slate Date: {date_label} (subject to change if latest min info comes in)_")
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    for idx, p in enumerate(ranked, start=1):
        game = p.get("game") or {}
        away = game.get("away_team") or "Away"
        home = game.get("home_team") or "Home"
        sport = (p.get("sport") or game.get("sport") or "").upper()
        pick_text = (p.get("pick_text") or "").strip()
        gem_sc = p.get("score_gemini")
        avg_sc = p.get("average_score")
        openai_sc = p.get("score_openai")
        oss_sc = p.get("score_gpt_oss")
        align = p.get("alignment") or {}

        gem_str = f"*{float(gem_sc):.1f}/10*" if gem_sc is not None else "N/A"
        avg_str = f"{float(avg_sc):.2f}/10" if avg_sc is not None else "N/A"
        other_models = []
        if openai_sc is not None:
            other_models.append(f"OpenAI {float(openai_sc):.1f}")
        if oss_sc is not None:
            other_models.append(f"GPT-OSS {float(oss_sc):.1f}")
        others_str = f" ({', '.join(other_models)})" if other_models else ""

        medal = "🥇" if idx == 1 else ("🥈" if idx == 2 else ("🥉" if idx == 3 else f"*{idx}.*"))
        lines.append(f"{medal} *#{idx}: [{sport}] {pick_text}* _({away} @ {home})_")
        lines.append(f"   • 🤖 *Gemini 4 Argon Score:* {gem_str} | *AI Consensus Avg:* `{avg_str}`{others_str}")
        lines.append(f"   • 📊 *Sharp Cash-Tickets Direction:* {align.get('sharp_dir_summary', 'N/A')}")
        lines.append(f"   • 📈 *Positive RLM / LM Signs:* {align.get('lm_rlm_summary', 'None')}")

        # Include top 1-line nugget takeaway if available
        summary_bullets = [
            b.lstrip("•-* ").strip()
            for b in (p.get("ai_summary") or "").splitlines()
            if b.strip()
        ]
        if summary_bullets:
            lines.append(f"   • 💡 *Betsy Key Nugget:* {summary_bullets[0]}")
        lines.append("")

    return "\n".join(lines).strip()


def post_to_slack_cmd(message: str, channel: str, reply_to: str | None = None, is_alert: bool = False, dry_run: bool = False) -> bool:
    cmd = [sys.executable, str(REPO_DIR / "post_slack.py"), message, channel]
    if reply_to:
        cmd.extend(["--reply-to", str(reply_to)])
    if is_alert:
        cmd.append("--alert")
    if dry_run:
        cmd.append("--dry-run")
    res = subprocess.run(cmd, cwd=str(REPO_DIR), capture_output=True, text=True, check=False)
    if res.returncode != 0:
        print(f"[monitor_chao] Error posting to {channel} (reply_to={reply_to}): {res.stderr or res.stdout}")
        return False
    print(res.stdout.strip())
    return True


def run_chao_monitor(
    target_date: str | None = None,
    channel: str = SICSCORE_CHANNEL,
    betsy_channel: str = BETSY_CHANNEL,
    scrape_first: bool = False,
    force_reanalyze: bool = False,
    force_post: bool = False,
    providers: str = "openai,gemini,gpt_oss",
    dry_run: bool = False,
) -> int:
    if scrape_first:
        try:
            from sicscore_picks import run_sicscore_picks_monitor
            run_sicscore_picks_monitor(channel=channel, dry_run=dry_run)
        except Exception as exc:
            print(f"[monitor_chao] Warning running sicscore_picks scraper: {exc}")

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    resolve_missing_links_and_threads(cur, target_date=target_date)
    picks = fetch_chao_picks_with_games(cur, target_date=target_date)
    if not picks:
        print(f"[monitor_chao] No linked DrChao picks found for date={target_date or 'recent'}.")
        conn.close()
        return 0

    print(f"[monitor_chao] Found {len(picks)} linked DrChao pick(s) for date={target_date or 'recent'}.")

    # Step 1: Ensure every pick has valid pick-specific AI analysis + summary nuggets
    reanalyzed_any = False
    for p in picks:
        if force_reanalyze or not is_pick_analysis_valid(p):
            run_pipeline_for_pick(p, providers=providers, dry_run=dry_run)
            reanalyzed_any = True

    if reanalyzed_any and not dry_run:
        picks = fetch_chao_picks_with_games(cur, target_date=target_date)

    conn.close()

    # Step 2: Evaluate sharp market alignment & RLM/LM for each pick
    for p in picks:
        p["alignment"] = evaluate_market_alignment(p)

    state = load_state()
    state.setdefault("pick_alerts", {})
    state.setdefault("thread_summaries", {})
    state.setdefault("betsy_summaries", {})

    # Step 3: Post each pick's Block Kit alert card into its #sicscore thread
    newly_alerted_threads = set()
    for p in picks:
        mid_key = str(p["mid"])
        thread_ts = p.get("slack_message_id")
        thread_ts_str = f"{float(thread_ts):.6f}" if thread_ts else None

        if not force_post and mid_key in state["pick_alerts"]:
            print(f"[monitor_chao] Pick mid={mid_key} ({p['pick_text']}) already alerted; skipping individual card.")
            continue

        alert_msg = build_chao_pick_alert_message(p, p["alignment"])
        print(f"\n📨 [monitor_chao] Posting pick alert for mid={mid_key} to #{channel} (thread_ts={thread_ts_str}):")
        ok = post_to_slack_cmd(
            alert_msg,
            channel=channel,
            reply_to=thread_ts_str,
            is_alert=True,
            dry_run=dry_run,
        )
        if ok and not dry_run:
            state["pick_alerts"][mid_key] = {
                "pick_text": p["pick_text"],
                "thread_ts": thread_ts_str,
                "score_gemini": p.get("score_gemini"),
                "average_score": p.get("average_score"),
                "sent_at": dt.datetime.now(ZoneInfo("America/New_York")).isoformat(),
            }
            save_state(state)
            if thread_ts_str:
                newly_alerted_threads.add(thread_ts_str)

    # Step 4: Group picks by thread_ts and post ranked summary at the bottom of the Dr. Chao thread(s)
    # and post combined ranked summary to #betsy channel
    date_label = target_date or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    by_thread: dict[str, list[dict]] = {}
    for p in picks:
        if p.get("slack_message_id"):
            ts_str = f"{float(p['slack_message_id']):.6f}"
            by_thread.setdefault(ts_str, []).append(p)

    for ts_str, thread_picks in by_thread.items():
        if not force_post and ts_str in state["thread_summaries"] and ts_str not in newly_alerted_threads:
            continue
        # Post in thread if there are picks in this thread
        thread_summary_msg = format_ranked_summary_message(
            picks if len(by_thread) > 1 and len(thread_picks) >= 2 else thread_picks,
            date_label=date_label,
            for_betsy_channel=False,
        )
        print(f"\n📊 [monitor_chao] Posting ranked summary to #{channel} thread {ts_str}...")
        ok = post_to_slack_cmd(
            thread_summary_msg,
            channel=channel,
            reply_to=ts_str,
            is_alert=False,
            dry_run=dry_run,
        )
        if ok and not dry_run:
            state["thread_summaries"][ts_str] = dt.datetime.now(ZoneInfo("America/New_York")).isoformat()
            save_state(state)

    # Also post the full slate ranked summary to #betsy channel
    if force_post or date_label not in state["betsy_summaries"] or newly_alerted_threads:
        betsy_summary_msg = format_ranked_summary_message(
            picks,
            date_label=date_label,
            for_betsy_channel=True,
        )
        print(f"\n📢 [monitor_chao] Posting 'Dr. Chao & Betsy's best bets of the day' summary to #{betsy_channel}...")
        ok = post_to_slack_cmd(
            betsy_summary_msg,
            channel=betsy_channel,
            reply_to=None,
            is_alert=False,
            dry_run=dry_run,
        )
        if ok and not dry_run:
            state["betsy_summaries"][date_label] = dt.datetime.now(ZoneInfo("America/New_York")).isoformat()
            save_state(state)

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Monitor Dr. Chao picks, run AI pick pipeline, and post thread alerts + ranked summaries.")
    parser.add_argument("--date", type=str, default=None, help="Target date YYYY-MM-DD (default: recent/today).")
    parser.add_argument("--channel", type=str, default=SICSCORE_CHANNEL, help="Slack channel for pick threads (default: sicscore).")
    parser.add_argument("--betsy-channel", type=str, default=BETSY_CHANNEL, help="Slack channel for best bets announcement (default: betsy).")
    parser.add_argument("--scrape", action="store_true", help="Run sicscore_picks.py scraper before processing linked picks.")
    parser.add_argument("--force-reanalyze", action="store_true", help="Force re-running AI pick pipeline on all matched picks.")
    parser.add_argument("--force-post", action="store_true", help="Force posting Slack thread alerts and summaries even if already sent.")
    parser.add_argument("--providers", type=str, default="openai,gemini,gpt_oss", help="Providers for run_pick_pipeline.py.")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without running models or posting to Slack.")
    args = parser.parse_args()

    return run_chao_monitor(
        target_date=args.date,
        channel=args.channel,
        betsy_channel=args.betsy_channel,
        scrape_first=args.scrape,
        force_reanalyze=args.force_reanalyze,
        force_post=args.force_post,
        providers=args.providers,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    sys.exit(main())
