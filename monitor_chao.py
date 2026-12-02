#!/usr/bin/env python3
"""
monitor_chao.py

Monitors Dr. Chao's official plays (expert_name='DrChao' in temp.picks):
1. Links any unlinked Dr. Chao picks to sports.data (via sicscore_picks.resolve_game_link)
   and backfills missing parent Slack thread timestamps (slack_message_id) from #sicscore.
2. Automatically runs each linked pick through the AI pick pipeline (run_pick_pipeline.py)
   to generate multi-model AI scores (including Gemini 4 Neon) and summary nuggets (ai_summary).
3. Posts each pick's Block Kit alert card into #sicscore in the THREAD of Dr. Chao's picks post.
4. At the end of all the alerts, ranks the picks from best to worst and notates:
   - Gemini 4 Neon's score (and overall AI consensus score) for each play,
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
SICSCORE_CHANNEL = "sicsports"
SICSCORE_CHANNEL_ID = "C0BTU54LMME"
BETSY_CHANNEL = "sicsports"
BETSY_CHANNEL_ID = "C0BTU54LMME"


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
              AND (created_at::date BETWEEN %s::date - INTERVAL '2 days' AND %s::date + INTERVAL '1 day')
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

    # 1. Resolve missing or qualifier-mismatched sports_data_id links
    linked_for_pikkit = set()
    for mid, vsingameid, sport, pick_text, prop, sd_id, slack_ts, created_at in rows:
        created_date = created_at.strftime("%Y-%m-%d") if created_at else None
        ref_date = target_date if (target_date and created_date and abs((dt.date.fromisoformat(target_date[:10]) - dt.date.fromisoformat(created_date)).days) <= 1) else (created_date or target_date)
        if not sd_id or sd_id <= 0:
            new_sd_id = resolve_game_link(cur, (sport or "NBA").upper(), pick_text, target_date=ref_date)
            if new_sd_id and new_sd_id > 0:
                cur.execute("UPDATE temp.picks SET sports_data_id = %s WHERE mid = %s", (new_sd_id, mid))
                linked_for_pikkit.add(int(new_sd_id))
                print(f"[monitor_chao] Linked DrChao pick mid={mid} ('{pick_text}') -> sports.data id={new_sd_id}")
        elif not prop:
            # Verify non-prop picks against qualifier mismatches (e.g. 'Georgia' mislinked to 'Georgia ST Panthers')
            cur.execute("SELECT home_team, away_team, date::date FROM sports.data WHERE id = %s", (sd_id,))
            g_chk = cur.fetchone()
            if g_chk:
                hm_chk, aw_chk, g_dt_chk = g_chk
                chk_date = str(g_dt_chk) if g_dt_chk else ref_date
                new_sd_id = resolve_game_link(cur, (sport or "NBA").upper(), pick_text, target_date=chk_date)
                if new_sd_id and new_sd_id > 0 and new_sd_id != sd_id:
                    cur.execute("UPDATE temp.picks SET sports_data_id = %s WHERE mid = %s", (new_sd_id, mid))
                    linked_for_pikkit.add(int(new_sd_id))
                    print(f"[monitor_chao] Corrected DrChao pick link mid={mid} ('{pick_text}') from id={sd_id} -> id={new_sd_id}")
        elif prop and sd_id and int(sd_id) > 0:
            linked_for_pikkit.add(int(sd_id))

    # Immediately refresh Pikkit prop markets for newly linked / prop games so AI models have fresh prop data
    if linked_for_pikkit:
        try:
            from pikkit_props_store import refresh_pikkit_props_for_games
            pk_res = refresh_pikkit_props_for_games(cur.connection, sorted(linked_for_pikkit))
            print(f"[monitor_chao] Immediately refreshed Pikkit prop data for linked games: {pk_res}")
        except Exception as pk_exc:
            print(f"[monitor_chao] Warning refreshing Pikkit props for linked games: {pk_exc}")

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


def fetch_chao_picks_with_games(cur, target_date: str | None = None, sport: str | None = None) -> list[dict]:
    """
    Fetches linked DrChao picks along with their sports.data context, splits_features,
    and Pikkit player prop / Golden Prop trajectory telemetry.
    """
    from pikkit_props_store import (
        ensure_temp_picks_prop_columns,
        estimate_golden_prop_ability,
        parse_pick_text_prop_details,
    )
    from splits_helper import CONTEXT_COLUMNS, row_to_context

    ensure_temp_picks_prop_columns(cur)

    if target_date:
        date_filter_sql = "AND d.date::date = %s::date"
        params: list = [target_date]
    else:
        today_str = dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        date_filter_sql = "AND (d.date::date >= %s::date OR p.created_at >= NOW() - INTERVAL '36 hours')"
        params = [today_str]
    if sport:
        date_filter_sql += " AND UPPER(p.sport) = %s"
        params.append(sport.upper().strip())

    cur.execute(
        f"""
        SELECT p.mid, p.vsingameid, p.sport, p.pick_text, p.prop, p.sports_data_id,
               p.slack_message_id, p.score_openai, p.score_gemini, p.score_gpt_oss,
               p.score_claude, p.average_score, p.ai_summary,
               p.prediction_openai_text, p.prediction_gemini_text,
               p.prediction_gpt_oss_text, p.prediction_claude_text,
               p.result, p.created_at,
               p.prop_direction, p.pk_total_picks, p.pk_over_picks, p.pk_under_picks,
               p.pk_over_pct, p.pk_under_pct, p.pk_over_odds, p.pk_under_odds, p.score_50_50
        FROM temp.picks p
        JOIN sports.data d ON p.sports_data_id = d.id
        WHERE p.expert_name = 'DrChao'
          AND p.sports_data_id IS NOT NULL
          AND p.sports_data_id > 0
          {date_filter_sql}
        ORDER BY (d.date >= NOW() - INTERVAL '2 hours') DESC, d.date ASC, p.created_at ASC, p.mid ASC
        """,
        tuple(params),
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
        "result", "created_at",
        "prop_direction", "pk_total_picks", "pk_over_picks", "pk_under_picks",
        "pk_over_pct", "pk_under_pct", "pk_over_odds", "pk_under_odds", "score_50_50",
    ]

    results = []
    q_cols = ", ".join(CONTEXT_COLUMNS)
    for r in pick_rows:
        item = dict(zip(pick_cols, r))
        cur.execute(f"SELECT {q_cols} FROM sports.data WHERE id = %s", (item["sports_data_id"],))
        g_row = cur.fetchone()
        item["game"] = row_to_context(g_row) if g_row else {}

        # Also fetch rot, status, is_final, start_time_confirmed and splits_features if available
        cur.execute(
            "SELECT rot, status, is_final, start_time_confirmed FROM sports.data WHERE id = %s",
            (item["sports_data_id"],),
        )
        meta_row = cur.fetchone()
        item["rot"] = meta_row[0] if meta_row else None
        if meta_row and isinstance(item["game"], dict):
            item["game"]["status"] = meta_row[1]
            item["game"]["is_final"] = meta_row[2]
            item["game"]["start_time_confirmed"] = meta_row[3]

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

        if item.get("prop"):
            parsed_prop = parse_pick_text_prop_details(item.get("pick_text") or "", sport=item.get("sport") or "")
            eff_dir = item.get("prop_direction") or parsed_prop.get("direction") or "UNDER"
            item["golden_prop"] = estimate_golden_prop_ability(
                direction=eff_dir,
                over_pct=item.get("pk_over_pct"),
                total_picks=item.get("pk_total_picks"),
                over_picks=item.get("pk_over_picks"),
                under_picks=item.get("pk_under_picks"),
                over_odds_am=item.get("pk_over_odds"),
                under_odds_am=item.get("pk_under_odds"),
                game_date=(item.get("game") or {}).get("date"),
                score_50_50=item.get("score_50_50"),
                score_openai=item.get("score_openai"),
                score_claude=item.get("score_claude"),
                sport=item.get("sport") or "",
            )
        else:
            item["golden_prop"] = None

        results.append(item)
    return results


def run_pipeline_for_pick(pick_item: dict, providers: str = "", dry_run: bool = False) -> bool:
    """
    Executes run_pick_pipeline.py for a linked Dr. Chao pick.
    Player props focus specifically on OpenAI + Claude (0.50/0.50 composite);
    full-game sides/totals run OpenAI, Gemini, and GPT-OSS.
    """
    if not providers:
        providers = "openai,claude" if pick_item.get("prop") else "openai,gemini,gpt_oss"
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
    core_team_str = re.sub(r"\s*\[\s*\d+\s*Stars?\s*\]\s*$", "", pick_text, flags=re.IGNORECASE).strip()
    core_team_str = re.sub(r"\s+[+-]\d{3,4}\s*$", "", core_team_str).strip()
    core_team_str = re.sub(r"\s+(?:ML|[+-]\d+(?:\.\d+)?|[OU]\d+(?:\.\d+)?.*)$", "", core_team_str, flags=re.IGNORECASE).strip()
    team_side = _match_team_side(core_team_str or pick_text, away, home)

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
            if float(t_raw) == 0.0 and float(c_raw) == 0.0:
                continue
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
            "matches_majority": len(active) > 0 and (
                (len(matching) > len(active) / 2.0 and sum(gaps) >= 0.0)
                or (len(matching) >= 2 and sum(gaps) >= 15.0)
            ),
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
        short_sharp_summary = (
            f"{verdict_icon} ({primary_stats['match_count']}/{primary_stats['active_count']} {dir_label}, "
            f"`{primary_stats['combined_gap']:+.1f}%`)"
        )
    else:
        tot_ok = primary_stats["matches_majority"]
        side_ok = secondary_stats["matches_majority"] if secondary_stats else False
        if tot_ok and side_ok:
            verdict_icon = "✅ YES (Both Total & Side)"
            short_verdict = "✅ YES"
        elif tot_ok:
            verdict_icon = "✅ YES (Game Total)"
            short_verdict = "✅ YES (Total)"
        elif side_ok:
            verdict_icon = "⚠️ PARTIAL (Team Side only; Total opposes)"
            short_verdict = "⚠️ PARTIAL (Side)"
        else:
            verdict_icon = "❌ NO"
            short_verdict = "❌ NO"
        sec_top = ", ".join(secondary_stats["top_sources"]) if (secondary_stats and secondary_stats["top_sources"]) else "none"
        sharp_dir_summary = (
            f"{verdict_icon} — {dir_label}: {primary_stats['match_count']}/{primary_stats['active_count']} sources "
            f"({primary_stats['combined_gap']:+.1f}% gap; {top_src_str}) | "
            f"{sec_label}: {secondary_stats['match_count']}/{secondary_stats['active_count']} sources "
            f"({secondary_stats['combined_gap']:+.1f}% gap; {sec_top})"
        )
        short_sharp_summary = (
            f"{short_verdict} (Tot {primary_stats['match_count']}/{primary_stats['active_count']} "
            f"`{primary_stats['combined_gap']:+.1f}%`; Side {secondary_stats['match_count']}/{secondary_stats['active_count']} "
            f"`{secondary_stats['combined_gap']:+.1f}%`)"
        )

    lm_rlm_summary = " | ".join(positive_signs) if positive_signs else "None (line movement opposes or flat)"
    short_lm_rlm_summary = " | ".join(positive_signs[:2]) if positive_signs else "None (opposes/flat)"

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
        "short_sharp_summary": short_sharp_summary,
        "lm_rlm_summary": lm_rlm_summary,
        "short_lm_rlm_summary": short_lm_rlm_summary,
    }


def build_slack_permalink(
    channel_id: str,
    message_ts: str | None,
    thread_ts: str | None = None,
    workspace_domain: str = "wallstreetsports",
) -> str | None:
    """
    Constructs a Slack permalink jumping directly to `message_ts` inside `thread_ts`
    in `channel_id` (e.g. the ranked summary at the bottom of the #sicscore thread).
    """
    if not message_ts:
        return None
    clean_msg_ts = str(message_ts).strip()
    p_code = "p" + clean_msg_ts.replace(".", "")
    if thread_ts:
        clean_th = f"{float(thread_ts):.6f}" if re.match(r"^\d+(?:\.\d+)?$", str(thread_ts)) else str(thread_ts)
        return f"https://{workspace_domain}.slack.com/archives/{channel_id}/{p_code}?thread_ts={clean_th}"
    return f"https://{workspace_domain}.slack.com/archives/{channel_id}/{p_code}"


def format_match_start_time(game: dict) -> str:
    """
    Formats the match start time in Eastern Time (e.g. '7:30 PM ET' or 'Time TBD' if midnight placeholder).
    """
    g_date = (game or {}).get("date")
    if isinstance(g_date, dt.datetime):
        if g_date.hour == 0 and g_date.minute == 0 and not (game or {}).get("start_time_confirmed"):
            return f"{g_date.strftime('%b %-d')} Time TBD"
        return g_date.strftime("%I:%M %p ET").lstrip("0")
    if g_date:
        s = str(g_date).strip()
        if "00:00:00" in s:
            return f"{s[:10]} Time TBD"
        return s
    return "Time TBD"


def has_pick_game_started(pick_item: dict, now_ny: dt.datetime | None = None) -> bool:
    """
    Returns True if a pick's game has already started (live/in-progress, halftime, final,
    or past a confirmed non-midnight kickoff time).
    """
    game = (pick_item or {}).get("game") or {}
    if game.get("is_final") is True:
        return True
    status_low = str(game.get("status") or "").strip().lower()
    if status_low in ("inprogress", "in_progress", "live", "halftime", "finished", "closed", "final", "complete"):
        return True
    g_date = game.get("date")
    if isinstance(g_date, dt.datetime):
        if g_date.hour == 0 and g_date.minute == 0 and not game.get("start_time_confirmed"):
            return False
        ref_now = (now_ny or dt.datetime.now(ZoneInfo("America/New_York"))).replace(tzinfo=None)
        return ref_now >= g_date.replace(tzinfo=None)
    return False


def build_chao_pick_alert_message(pick_item: dict, alignment: dict, base_url: str = "https://gpt-bet.com") -> str:
    """
    Formats a single linked Dr. Chao pick as a Betsy Block Kit alert payload string
    for `post_slack.py --alert --reply-to <thread_ts> <msg> sicscore`.
    """
    game = pick_item.get("game") or {}
    sport = (pick_item.get("sport") or game.get("sport") or "NBA").upper()
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
    rot = pick_item.get("rot") or ""
    time_lbl = format_match_start_time(game)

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
    claude_score = pick_item.get("score_claude")

    model_breakdown = []
    if gem_score is not None:
        model_breakdown.append(f"Gemini 4 Neon: {float(gem_score):.1f}/10")
    if openai_score is not None:
        model_breakdown.append(f"OpenAI: {float(openai_score):.1f}/10")
    if claude_score is not None and pick_item.get("prop"):
        model_breakdown.append(f"Claude: {float(claude_score):.1f}/10")
    if oss_score is not None and not pick_item.get("prop"):
        model_breakdown.append(f"GPT-OSS: {float(oss_score):.1f}/10")

    score_display = f"{float(avg_score):.1f}/10" if avg_score is not None else (
        f"{float(gem_score):.1f}/10" if gem_score is not None else ""
    )

    analysis_url = f"{base_url}/betsy/vsin/{pick_item['mid']}/analysis/"

    head_parts = ["🏥 DR. CHAO OFFICIAL PLAY:"]
    if time_lbl:
        head_parts.append(time_lbl)
    if sport:
        head_parts.append(sport)
    head_parts.append(instruction)
    if rot_str:
        head_parts.append(rot_str)

    comments_parts = [
        f"Sharp Cash-Tickets: {alignment['sharp_dir_summary']}",
        f"LM/RLM: {alignment['lm_rlm_summary']}",
    ]
    golden_prop = pick_item.get("golden_prop")
    if isinstance(golden_prop, dict) and golden_prop.get("slack_text"):
        comments_parts.append(f"🪙 {golden_prop['slack_text']}")

    msg_parts = [
        " ".join(head_parts).strip(),
        f"threshold: Dr. Chao ({stars_str}) | {' | '.join(model_breakdown) if model_breakdown else 'AI Pipeline'}",
        f"comments: {' | '.join(comments_parts)}",
        f"matchup: {away} @ {home} ({time_lbl})",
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

    return " ".join(part for part in msg_parts if part).strip()


def compute_rank_key(pick_item: dict) -> tuple:
    """
    Computes a composite sort key to rank Dr. Chao's picks from Best to Worst:
    - Props: 0.50 * OpenAI + 0.50 * Claude (eliminating GPT-OSS and heavy Gemini weight).
    - Game sides/totals: Gemini 4 Neon score + AI consensus average + star confidence + sharp market alignment.
    """
    gem = float(pick_item.get("score_gemini") or 0.0)
    avg = float(pick_item.get("average_score") or gem)
    align = pick_item.get("alignment") or {}
    matches_most = 1.0 if align.get("matches_most") else 0.0
    has_lm_rlm = 1.0 if align.get("has_positive_lm_rlm") else 0.0
    stars_num, _ = extract_stars_label(pick_item.get("pick_text") or "")

    if pick_item.get("prop"):
        oai = pick_item.get("score_openai")
        cld = pick_item.get("score_claude")
        if oai is not None and cld is not None:
            prop_ai = 0.50 * float(oai) + 0.50 * float(cld)
        elif oai is not None:
            prop_ai = float(oai)
        elif cld is not None:
            prop_ai = float(cld)
        else:
            prop_ai = avg
        composite = (
            prop_ai * 0.75
            + (stars_num - 1) * 0.85
            + matches_most * 0.75
            + has_lm_rlm * 0.40
        )
        return (
            round(composite, 3),
            stars_num,
            round(prop_ai, 3),
            round(prop_ai, 3),
            matches_most,
            align.get("primary_combined_gap", 0.0),
        )

    # Composite rank score centered on Gemini 4 Neon + AI consensus + Dr. Chao confidence (2★ vs 1★) + market confirmation
    composite = (
        gem * 0.50
        + avg * 0.25
        + (stars_num - 1) * 0.85
        + matches_most * 0.75
        + has_lm_rlm * 0.40
    )
    return (
        round(composite, 3),
        stars_num,
        gem,
        avg,
        matches_most,
        align.get("primary_combined_gap", 0.0),
    )


def format_ranked_summary_message(
    picks: list[dict],
    date_label: str,
    for_betsy_channel: bool = False,
    thread_summary_permalinks: dict[str, str] | None = None,
    default_summary_permalink: str | None = None,
    batch_num: int | None = None,
    preserve_order: bool = False,
    now_ny: dt.datetime | None = None,
) -> str:
    """
    Formats a clean, compact 1-line-per-play list of SIC Sports (Dr. Chao) plays for #sicsports.
    - When `preserve_order=False` (pre-game), sorts Best (#1) to Worst (#N).
    - When `preserve_order=True` (once games start), keeps the exact current locked order
      while updating live / ✅ / ❌ status in place as games start and settle.
    """
    ordered = list(picks) if preserve_order else sorted(picks, key=compute_rank_key, reverse=True)
    ref_now = now_ny or dt.datetime.now(ZoneInfo("America/New_York"))
    batch_tag = f" • Batch #{batch_num}" if (batch_num and batch_num > 1) else ""

    wins = 0
    losses = 0
    net_u = 0.0
    for p in ordered:
        res_v = p.get("result")
        ptxt = (p.get("pick_text") or "").strip()
        if res_v is True:
            wins += 1
            u_w, _ = compute_chao_units_and_risk("WIN", ptxt)
            net_u += u_w
        elif res_v is False:
            losses += 1
            u_l, _ = compute_chao_units_and_risk("LOSS", ptxt)
            net_u += u_l

    rec_tag = f" • *{wins}-{losses} ({net_u:+.2f}u)*" if (wins + losses) > 0 else ""
    try:
        pretty_dt = dt.date.fromisoformat(str(date_label)[:10]).strftime("%b %-d")
    except Exception:
        pretty_dt = date_label

    lines = [f"🏥 *SIC Sports Ranked Plays — {pretty_dt}*{batch_tag}{rec_tag}"]

    for idx, p in enumerate(ordered, start=1):
        game = p.get("game") or {}
        sport = (p.get("sport") or game.get("sport") or "").upper()
        raw_pick = (p.get("pick_text") or "").strip()
        stars_num, _ = extract_stars_label(raw_pick)
        clean_play = re.sub(r"\s*\[\s*\d+\s*Stars?\s*\]\s*$", "", raw_pick, flags=re.IGNORECASE).strip()
        star_badge = "★" * max(1, stars_num)

        gem_sc = p.get("score_gemini")
        avg_sc = p.get("average_score")
        eff_sc = float(avg_sc) if avg_sc is not None else (float(gem_sc) if gem_sc is not None else None)
        ai_lbl = f"`{eff_sc:.1f}`" if eff_sc is not None else "`-`"
        is_sub_4 = bool(eff_sc is not None and eff_sc < 4.0)

        align = p.get("alignment") or {}
        tags = [f"AI {ai_lbl}"]
        if align.get("matches_most"):
            tags.append("Sharp ✓")
        if align.get("has_positive_lm_rlm"):
            tags.append("RLM")
        if is_sub_4:
            tags.append("Fade <4.0")

        res_val = p.get("result")
        started = has_pick_game_started(p, ref_now)
        start_time_lbl = format_match_start_time(game)

        if res_val is True:
            status_icon = "✅"
            state_sfx = ""
        elif res_val is False:
            status_icon = "❌"
            state_sfx = ""
        elif started:
            status_icon = "🔴"
            state_sfx = " _(Live)_"
        else:
            status_icon = "⏳"
            state_sfx = f" _({start_time_lbl})_" if start_time_lbl else ""

        tag_str = " • ".join(tags)
        lines.append(
            f"{idx}. {status_icon} *[{sport}] {clean_play}* [{star_badge}]{state_sfx} — {tag_str}"
        )

    return "\n".join(lines).strip()


# ---------------------------------------------------------------------------
# Grading Helpers for Dr. Chao Picks (Sides, Totals, 2H, Team Totals & Props)
# ---------------------------------------------------------------------------

ESPN_SPORT_PATHS = {
    "NBA": "basketball/nba",
    "WNBA": "basketball/wnba",
    "NFL": "football/nfl",
    "CFB": "football/college-football",
    "CBB": "basketball/mens-college-basketball",
    "MLB": "baseball/mlb",
    "NHL": "hockey/nhl",
}

_ESPN_SCOREBOARD_CACHE: dict[tuple[str, str], list[dict]] = {}
_ESPN_SUMMARY_CACHE: dict[tuple[str, str], dict] = {}


def _get_espn_scoreboard(sport: str, date_yyyymmdd: str) -> list[dict]:
    import requests
    key = (sport.upper(), date_yyyymmdd)
    if key not in _ESPN_SCOREBOARD_CACHE:
        path = ESPN_SPORT_PATHS.get(sport.upper())
        if not path:
            return []
        url = f"https://site.api.espn.com/apis/site/v2/sports/{path}/scoreboard?dates={date_yyyymmdd}&limit=200"
        try:
            _ESPN_SCOREBOARD_CACHE[key] = requests.get(url, timeout=10).json().get("events", [])
        except Exception:
            _ESPN_SCOREBOARD_CACHE[key] = []
    return _ESPN_SCOREBOARD_CACHE[key]


def _get_espn_summary(sport: str, event_id: str) -> dict:
    import requests
    key = (sport.upper(), str(event_id))
    if key not in _ESPN_SUMMARY_CACHE:
        path = ESPN_SPORT_PATHS.get(sport.upper())
        if not path:
            return {}
        url = f"https://site.api.espn.com/apis/site/v2/sports/{path}/summary?event={event_id}"
        try:
            _ESPN_SUMMARY_CACHE[key] = requests.get(url, timeout=10).json()
        except Exception:
            _ESPN_SUMMARY_CACHE[key] = {}
    return _ESPN_SUMMARY_CACHE[key]


def _norm_player_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower().replace("jr", "").replace("iii", "").replace("ii", ""))


def _match_team_side(team_str: str, away_team: str, home_team: str) -> str:
    def _norm(s: str) -> str:
        s = re.sub(r"\bState\b", "st", (s or "").lower(), flags=re.IGNORECASE)
        s = re.sub(r"\bInternational\b", "intl", s, flags=re.IGNORECASE)
        return s.strip()

    ts = _norm(team_str)
    aw = _norm(away_team)
    hm = _norm(home_team)
    if aw and (aw in ts or ts in aw):
        return "away"
    if hm and (hm in ts or ts in hm):
        return "home"
    ts_toks = [t for t in re.split(r"\W+", ts) if len(t) >= 2]
    aw_toks = [t for t in re.split(r"\W+", aw) if len(t) >= 2]
    hm_toks = [t for t in re.split(r"\W+", hm) if len(t) >= 2]

    def _score_toks(cand_toks: list[str]) -> int:
        if "st" in cand_toks and "st" not in ts_toks:
            return -10
        if "st" in ts_toks and "st" not in cand_toks:
            return -10
        return sum(2 if t in cand_toks else (1 if len(t) >= 4 and any(ct.startswith(t) for ct in cand_toks) else 0) for t in ts_toks)

    aw_hits = _score_toks(aw_toks)
    hm_hits = _score_toks(hm_toks)
    if aw_hits > hm_hits:
        return "away"
    if hm_hits > aw_hits:
        return "home"
    return "home"


def extract_odds_from_pick_text(pick_text: str, default_odds: int = -110) -> int:
    clean = re.sub(r"\s*\[\s*\d+\s*Stars?\s*\]\s*$", "", pick_text or "", flags=re.IGNORECASE).strip()
    clean = re.sub(r"\s*\(Live\)\s*", " ", clean, flags=re.IGNORECASE).strip()
    m_odds = re.search(r"\s+([+-]\d{3,4})\s*$", clean)
    if m_odds:
        try:
            return int(m_odds.group(1))
        except Exception:
            pass
    return default_odds


def compute_chao_units_and_risk(outcome: str, pick_text: str) -> tuple[float, float]:
    """
    Computes (units, risk) using standard betting convention:
    - Favorite (-120): risk 1.20u to win +1.00u (or standard 1u risk -> +0.83u).
      Matches morning_alert_summary.py convention:
      For negative odds (-X): risk = X/100.0, win = +1.00u, loss = -(X/100.0)u
      For positive odds (+X): risk = 1.00u, win = +(X/100.0)u, loss = -1.00u
    """
    odds = extract_odds_from_pick_text(pick_text, default_odds=-110)
    if odds < 0:
        risk = abs(odds) / 100.0
        win_u = 1.0
    else:
        risk = 1.0
        win_u = odds / 100.0

    if outcome == "WIN":
        return round(win_u, 4), round(risk, 4)
    if outcome == "LOSS":
        return round(-risk, 4), round(risk, 4)
    return 0.0, 0.0


def grade_single_chao_pick(
    sport: str,
    pick_text: str,
    is_prop: bool,
    g_date: dt.date,
    away_team: str,
    home_team: str,
    away_score,
    home_score,
    is_final: bool,
) -> tuple[str, bool | None, str]:
    """
    Grades a single Dr. Chao pick (side, total, ML, 2H, team total, or player prop).
    Returns `(outcome_str, db_result_bool_or_none, result_detail_str)` where:
    - outcome_str in ("WIN", "LOSS", "PUSH", "PENDING")
    - db_result_bool_or_none is True (WIN), False (LOSS), or None (PUSH/VOID/PENDING)
    """
    if not is_final or away_score is None or home_score is None:
        return "PENDING", None, ""

    clean = re.sub(r"\s*\[\s*\d+\s*Stars?\s*\]\s*$", "", pick_text or "", flags=re.IGNORECASE).strip()
    clean = re.sub(r"\s*\(Live\)\s*", " ", clean, flags=re.IGNORECASE).strip()
    m_odds = re.search(r"\s+([+-]\d{3,4})\s*$", clean)
    body = clean[:m_odds.start()].strip() if m_odds else clean

    a_sc = float(away_score)
    h_sc = float(home_score)
    date_str = g_date.strftime("%Y%m%d") if hasattr(g_date, "strftime") else str(g_date)[:10].replace("-", "")

    # 1. Second-Half (2H) picks
    if re.search(r"\b2H\b", body, re.IGNORECASE):
        body_no_2h = re.sub(r"\b2H\b", "", body, flags=re.IGNORECASE).strip()
        events = _get_espn_scoreboard(sport, date_str)
        for ev in events:
            ev_name = (ev.get("name") or "").lower()
            aw_tok = [t for t in re.split(r"\W+", (away_team or "").lower()) if len(t) >= 4]
            hm_tok = [t for t in re.split(r"\W+", (home_team or "").lower()) if len(t) >= 4]
            if any(t in ev_name for t in aw_tok) and any(t in ev_name for t in hm_tok):
                comp = (ev.get("competitions") or [{}])[0]
                comps = comp.get("competitors", [])
                h_2h = a_2h = None
                for c in comps:
                    ls = c.get("linescores", [])
                    if len(ls) >= 4:
                        sc_2h = sum(float(x.get("value", 0)) for x in ls[2:])
                        if c.get("homeAway") == "home":
                            h_2h = sc_2h
                        else:
                            a_2h = sc_2h
                if h_2h is not None and a_2h is not None:
                    m_tot = re.search(r"\b([OU])\s*(\d+(?:\.\d+)?)\b", body_no_2h, re.IGNORECASE)
                    if m_tot:
                        ou = m_tot.group(1).upper()
                        line = float(m_tot.group(2))
                        tot_2h = h_2h + a_2h
                        if tot_2h == line:
                            return "PUSH", None, f"2H Tot {tot_2h:.0f}"
                        win = (tot_2h > line) if ou == "O" else (tot_2h < line)
                        return ("WIN" if win else "LOSS"), win, f"2H Tot {tot_2h:.0f}"
                    m_sp = re.search(r"^(.+?)\s+([+-]\d+(?:\.\d+)?)$", body_no_2h)
                    if m_sp:
                        side = _match_team_side(m_sp.group(1), away_team, home_team)
                        line = float(m_sp.group(2))
                        margin = (a_2h - h_2h) if side == "away" else (h_2h - a_2h)
                        if margin + line == 0:
                            return "PUSH", None, f"2H {a_2h:.0f}-{h_2h:.0f}"
                        win = (margin + line) > 0
                        return ("WIN" if win else "LOSS"), win, f"2H {a_2h:.0f}-{h_2h:.0f}"
        return "PENDING", None, "2H ungraded"

    # 2. Team Total picks
    m_tt = re.search(r"^(.+?)\s+([OU])(\d+(?:\.\d+)?)\s+Team\s+Total", body, re.IGNORECASE)
    if m_tt:
        side = _match_team_side(m_tt.group(1), away_team, home_team)
        ou = m_tt.group(2).upper()
        line = float(m_tt.group(3))
        tm_sc = a_sc if side == "away" else h_sc
        if tm_sc == line:
            return "PUSH", None, f"TT {tm_sc:.0f}"
        win = (tm_sc > line) if ou == "O" else (tm_sc < line)
        return ("WIN" if win else "LOSS"), win, f"TT {tm_sc:.0f}"

    # 3. Player Props via ESPN Boxscore API
    if is_prop:
        m_prop = re.search(r"^([A-Za-z.\s'-]+?)(?:\s*\(([^)]+)\))?\s+([OU])(\d+(?:\.\d+)?)\s*(.*)$", body, re.IGNORECASE)
        if m_prop:
            player_name = m_prop.group(1).strip()
            ou = m_prop.group(3).upper()
            line = float(m_prop.group(4))
            stat_type = (m_prop.group(5) or "points").strip().lower()
            p_norm = _norm_player_name(player_name)

            base_date = g_date if isinstance(g_date, dt.date) else dt.date.fromisoformat(str(g_date)[:10])
            for d_off in (0, -1, 1):
                d_str = (base_date + dt.timedelta(days=d_off)).strftime("%Y%m%d")
                events = _get_espn_scoreboard(sport, d_str)
                for ev in events:
                    ev_name = (ev.get("name") or "").lower()
                    aw_tok = [t for t in re.split(r"\W+", (away_team or "").lower()) if len(t) >= 4]
                    hm_tok = [t for t in re.split(r"\W+", (home_team or "").lower()) if len(t) >= 4]
                    if not (any(t in ev_name for t in aw_tok) or any(t in ev_name for t in hm_tok)):
                        continue
                    summ = _get_espn_summary(sport, ev["id"])
                    players_groups = summ.get("boxscore", {}).get("players", [])
                    if not players_groups:
                        continue
                    found_ath = None
                    for t_grp in players_groups:
                        for st_blk in t_grp.get("statistics", []):
                            b_name = (st_blk.get("name") or "").lower()
                            labels = [l.upper() for l in st_blk.get("labels", [])]
                            for ath in st_blk.get("athletes", []):
                                aname = ath.get("athlete", {}).get("displayName", "")
                                an_norm = _norm_player_name(aname)
                                if an_norm and (an_norm == p_norm or p_norm in an_norm or an_norm in p_norm):
                                    if ath.get("didNotPlay"):
                                        return "PUSH", None, "DNP (Void)"
                                    stats = ath.get("stats", [])
                                    if not stats:
                                        continue
                                    smap = dict(zip(labels, stats))
                                    if found_ath is None:
                                        found_ath = {}
                                    found_ath.update(smap)
                                    if b_name:
                                        found_ath[f"{b_name}_YDS"] = smap.get("YDS")
                    if found_ath is not None:
                        min_val = str(found_ath.get("MIN", "")).strip()
                        if min_val in ("0", "0:00", "--") and "PTS" in found_ath:
                            return "PUSH", None, "DNP (0 MIN)"

                        def _fval(k: str) -> float:
                            try:
                                return float(found_ath.get(k, 0))
                            except Exception:
                                return 0.0

                        if stat_type in ("pra", "points+rebounds+assists", "pts+reb+ast"):
                            val = _fval("PTS") + _fval("REB") + _fval("AST")
                            lbl = f"{val:.0f} PRA"
                        elif stat_type in ("p+r", "points+rebounds", "pts+reb"):
                            val = _fval("PTS") + _fval("REB")
                            lbl = f"{val:.0f} P+R"
                        elif stat_type in ("p+a", "points+assists", "pts+ast"):
                            val = _fval("PTS") + _fval("AST")
                            lbl = f"{val:.0f} P+A"
                        elif stat_type in ("r+a", "rebounds+assists", "reb+ast"):
                            val = _fval("REB") + _fval("AST")
                            lbl = f"{val:.0f} R+A"
                        elif "reb" in stat_type:
                            val = _fval("REB")
                            lbl = f"{val:.0f} REB"
                        elif "ast" in stat_type or "assist" in stat_type:
                            val = _fval("AST")
                            lbl = f"{val:.0f} AST"
                        elif "receiving" in stat_type:
                            val = float(found_ath.get("receiving_YDS") or _fval("YDS"))
                            lbl = f"{val:.0f} REC YDS"
                        elif "rushing" in stat_type:
                            val = float(found_ath.get("rushing_YDS") or _fval("YDS"))
                            lbl = f"{val:.0f} RUSH YDS"
                        else:
                            val = _fval("PTS")
                            lbl = f"{val:.0f} PTS"

                        if val == line:
                            return "PUSH", None, lbl
                        win = (val > line) if ou == "O" else (val < line)
                        return ("WIN" if win else "LOSS"), win, lbl
                    return "PUSH", None, "DNP (Void)"
        return "PENDING", None, "Prop ungraded"

    # 4. Full-game Total (e.g. "Indiana Pacers - Brooklyn Nets O231.5")
    m_tot = re.search(r"\b([OU])(\d+(?:\.\d+)?)\s*$", body, re.IGNORECASE)
    if m_tot:
        ou = m_tot.group(1).upper()
        line = float(m_tot.group(2))
        tot = a_sc + h_sc
        if tot == line:
            return "PUSH", None, f"{a_sc:.0f}-{h_sc:.0f} (Tot {tot:.0f})"
        win = (tot > line) if ou == "O" else (tot < line)
        return ("WIN" if win else "LOSS"), win, f"{a_sc:.0f}-{h_sc:.0f} (Tot {tot:.0f})"

    # 5. Full-game Moneyline (e.g. "Atlanta Hawks ML")
    m_ml = re.search(r"^(.+?)\s+ML\s*$", body, re.IGNORECASE)
    if m_ml:
        side = _match_team_side(m_ml.group(1), away_team, home_team)
        margin = (a_sc - h_sc) if side == "away" else (h_sc - a_sc)
        if margin == 0:
            return "PUSH", None, f"{a_sc:.0f}-{h_sc:.0f}"
        win = margin > 0
        return ("WIN" if win else "LOSS"), win, f"{a_sc:.0f}-{h_sc:.0f}"

    # 6. Full-game Spread (e.g. "Toronto Raptors -4.5")
    m_sp = re.search(r"^(.+?)\s+([+-]\d+(?:\.\d+)?)\s*$", body)
    if m_sp:
        side = _match_team_side(m_sp.group(1), away_team, home_team)
        line = float(m_sp.group(2))
        margin = (a_sc - h_sc) if side == "away" else (h_sc - a_sc)
        if margin + line == 0:
            return "PUSH", None, f"{a_sc:.0f}-{h_sc:.0f}"
        win = (margin + line) > 0
        return ("WIN" if win else "LOSS"), win, f"{a_sc:.0f}-{h_sc:.0f}"

    return "PENDING", None, ""


def grade_chao_picks(cur, lookback_days: int = 30, force: bool = False) -> int:
    """
    Grades finished Dr. Chao picks in `temp.picks` over the last `lookback_days`
    and persists `result = True/False` for WIN/LOSS outcomes.
    """
    cur.execute(
        """
        SELECT p.mid, p.sport, p.pick_text, p.prop, p.result,
               d.date::date, d.away_team, d.home_team, d.away_score, d.home_score,
               (d.is_final IS TRUE OR LOWER(COALESCE(d.status, '')) IN ('finished', 'closed', 'final', 'complete')) AS is_done
        FROM temp.picks p
        JOIN sports.data d ON p.sports_data_id = d.id
        WHERE p.expert_name = 'DrChao'
          AND d.date >= NOW() - (%s || ' days')::interval
        ORDER BY d.date DESC, p.mid ASC
        """,
        (str(lookback_days),),
    )
    rows = cur.fetchall()
    updated = 0
    for mid, sport, pick_text, is_prop, curr_res, g_date, aw, hm, a_sc, h_sc, is_done in rows:
        if not is_done:
            continue
        if curr_res is not None and not force:
            continue
        outcome, db_bool, _ = grade_single_chao_pick(
            sport or "NBA", pick_text, bool(is_prop), g_date, aw, hm, a_sc, h_sc, bool(is_done)
        )
        if db_bool is not None and DISTINCT_FROM_BOOL(curr_res, db_bool):
            cur.execute("UPDATE temp.picks SET result = %s, modified_at = NOW() WHERE mid = %s", (db_bool, mid))
            updated += 1
    return updated


def DISTINCT_FROM_BOOL(a, b) -> bool:
    return (a is None and b is not None) or (a is not None and b is None) or (bool(a) != bool(b))


def post_to_slack_cmd(
    message: str,
    channel: str,
    reply_to: str | None = None,
    update_ts: str | None = None,
    is_alert: bool = False,
    dry_run: bool = False,
) -> tuple[bool, str | None]:
    cmd = [sys.executable, str(REPO_DIR / "post_slack.py"), message, channel]
    if update_ts:
        cmd.extend(["--update-ts", str(update_ts)])
    elif reply_to:
        cmd.extend(["--reply-to", str(reply_to)])
    if is_alert:
        cmd.append("--alert")
    if dry_run:
        cmd.append("--dry-run")
    res = subprocess.run(cmd, cwd=str(REPO_DIR), capture_output=True, text=True, check=False)
    if res.returncode != 0 and update_ts:
        print(f"[monitor_chao] Warning updating ts={update_ts} in {channel} ({res.stderr or res.stdout}); falling back to new post.")
        return post_to_slack_cmd(
            message=message,
            channel=channel,
            reply_to=reply_to,
            update_ts=None,
            is_alert=is_alert,
            dry_run=dry_run,
        )
    if res.returncode != 0:
        print(f"[monitor_chao] Error posting to {channel} (reply_to={reply_to}): {res.stderr or res.stdout}")
        return False, None
    out = res.stdout.strip()
    print(out)
    # Extract last `at ts <ts>` from post_slack output
    ts_matches = re.findall(r"at ts (\d+\.\d+)", out)
    posted_ts = ts_matches[-1] if ts_matches else update_ts
    return True, posted_ts


def run_chao_monitor(
    target_date: str | None = None,
    sport: str | None = None,
    channel: str = SICSCORE_CHANNEL,
    betsy_channel: str = BETSY_CHANNEL,
    scrape_first: bool = False,
    force_reanalyze: bool = False,
    force_post: bool = False,
    betsy_only: bool = False,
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
    grade_chao_picks(cur, lookback_days=30)
    picks = fetch_chao_picks_with_games(cur, target_date=target_date, sport=sport)
    if not picks:
        print(f"[monitor_chao] No linked DrChao picks found for date={target_date or 'recent'}.")
        conn.close()
        return 0

    print(f"[monitor_chao] Found {len(picks)} linked DrChao pick(s) for date={target_date or 'recent'}.")

    state = load_state()
    state.setdefault("pick_alerts", {})
    state.setdefault("thread_summaries", {})
    state.setdefault("betsy_summaries", {})
    state.setdefault("ordering_batches", {})

    # Step 1: Ensure every pick has valid pick-specific AI analysis + summary nuggets
    # before ranking and posting/editing the batch slots in ranked order.
    reanalyzed_any = False
    reanalyzed_mids: set[str] = set()

    for p in picks:
        mid_key = str(p["mid"])
        if force_reanalyze or not is_pick_analysis_valid(p):
            run_pipeline_for_pick(p, providers=providers, dry_run=dry_run)
            reanalyzed_any = True
            reanalyzed_mids.add(mid_key)

    if reanalyzed_any and not dry_run:
        picks = fetch_chao_picks_with_games(cur, target_date=target_date, sport=sport)

    conn.close()

    # Step 2: Evaluate sharp market alignment & RLM/LM for each pick
    for p in picks:
        p["alignment"] = evaluate_market_alignment(p)

    # Step 3: Manage Pre-Game Ordering Batches & In-Place Slot Re-Ordering
    # While no pick in the active batch has started, any newly arriving picks join the active batch
    # and all picks in the active batch are re-ordered (#1 Best -> #N Worst) by editing existing
    # thread message slots in place (--update-ts) and appending any extra slots at the bottom.
    # Once ANY pick in a batch starts, that batch locks (started=True) and subsequent picks
    # start a new ordering batch (Batch #2, etc.).
    now_ny = dt.datetime.now(ZoneInfo("America/New_York"))
    date_label = target_date or now_ny.strftime("%Y-%m-%d")
    pick_by_mid: dict[int, dict] = {
        int(p["mid"]): p for p in picks if p.get("mid") is not None
    }

    def _pick_date_str(p: dict) -> str:
        gd = (p.get("game") or {}).get("date")
        if hasattr(gd, "strftime"):
            return gd.strftime("%Y-%m-%d")
        return str(gd or "")[:10]

    # Route ALL SIC Sports re-ranks strictly to #sicsports (never #betsy)
    rerank_channel = "sicsports"
    state.setdefault("sicsports_summaries", {})
    state.setdefault("reacted_picks", {})

    def _react_settled_chao_picks(batch_picks: list[dict]) -> None:
        """Add ✅ / ❌ Slack reactions onto settled #sicsports pick alert messages."""
        to_react: list[tuple[str, str, str]] = []
        for p in batch_picks:
            res_v = p.get("result")
            if res_v not in (True, False):
                continue
            mid_k = str(p["mid"])
            emoji = "white_check_mark" if res_v is True else "x"
            if state["reacted_picks"].get(mid_k) == emoji:
                continue
            pa = state["pick_alerts"].get(mid_k) or {}
            msg_ts = pa.get("reply_ts") or (f"{float(p['slack_message_id']):.6f}" if p.get("slack_message_id") else None)
            if msg_ts:
                to_react.append((mid_k, str(msg_ts), emoji))

        if not to_react:
            return
        if dry_run:
            for mid_k, msg_ts, emoji in to_react:
                print(f"[monitor_chao] [dry-run] Would react :{emoji}: on ts={msg_ts} in #{rerank_channel} (mid={mid_k})")
            return

        try:
            from post_slack import PICKALERTS_SLACK_TOKEN_ENVS, LEGACY_SLACK_TOKEN_ENVS, first_env_value, load_dotenv
            from slack_sdk import WebClient
            load_dotenv(str(REPO_DIR / ".env"))
            load_dotenv(str(REPO_DIR / ".env.local"))
            tok, _ = first_env_value(PICKALERTS_SLACK_TOKEN_ENVS + LEGACY_SLACK_TOKEN_ENVS)
            if not tok:
                return
            cl = WebClient(token=tok)
            changed_react = False
            for mid_k, msg_ts, emoji in to_react:
                try:
                    cl.reactions_add(channel=SICSCORE_CHANNEL_ID, name=emoji, timestamp=msg_ts)
                    state["reacted_picks"][mid_k] = emoji
                    changed_react = True
                except Exception as r_exc:
                    if "already_reacted" in str(r_exc):
                        state["reacted_picks"][mid_k] = emoji
                        changed_react = True
            if changed_react:
                save_state(state)
        except Exception as exc:
            print(f"[monitor_chao] Warning reacting to settled picks: {exc}")

    # Only include picks belonging to `date_label` (or future slates) in today's batch
    eligible_today_picks = [
        p for p in picks
        if (target_date and _pick_date_str(p) == date_label)
        or (not target_date and _pick_date_str(p) >= date_label)
    ]

    batches: list[dict] = state["ordering_batches"].setdefault(date_label, [])

    # Prune any accidental stale prior-day mids from an unstarted or midnight-seeded batch
    for b in batches:
        b["mids"] = [
            int(m) for m in (b.get("mids") or [])
            if int(m) not in pick_by_mid or _pick_date_str(pick_by_mid[int(m)]) >= date_label or bool(target_date)
        ]
    batches[:] = [b for b in batches if b.get("mids")]

    if not batches and eligible_today_picks:
        seeded_picks = [
            p for p in eligible_today_picks
            if str(p.get("mid")) in state["pick_alerts"]
        ]
        if seeded_picks:
            seeded_thread_slots: dict[str, list[str]] = {}
            by_th_seed: dict[str, list[dict]] = {}
            for p in seeded_picks:
                if p.get("slack_message_id"):
                    th_ts = f"{float(p['slack_message_id']):.6f}"
                    by_th_seed.setdefault(th_ts, []).append(p)
            for th_ts, th_p_list in by_th_seed.items():
                ts_set: set[str] = set()
                for p in th_p_list:
                    r_ts = (state["pick_alerts"].get(str(p["mid"])) or {}).get("reply_ts")
                    if r_ts:
                        ts_set.add(str(r_ts))
                sum_ts = (state["thread_summaries"].get(th_ts) or {}).get("summary_ts")
                if sum_ts:
                    ts_set.add(str(sum_ts))
                seeded_thread_slots[th_ts] = sorted(ts_set, key=lambda x: float(x))

            existing_sic_ts = (state["sicsports_summaries"].get(date_label) or {}).get("ts")
            seeded_ranked = sorted(seeded_picks, key=compute_rank_key, reverse=True)
            batches.append({
                "batch_num": 1,
                "started": any(has_pick_game_started(p, now_ny) for p in seeded_picks),
                "mids": [int(p["mid"]) for p in seeded_ranked],
                "thread_slots": seeded_thread_slots,
                "sicsports_ts": existing_sic_ts,
                "updated_at": now_ny.isoformat(),
            })

    # Lock any existing unstarted batch where at least one game has now kicked off
    for b in batches:
        b_picks_existing = [pick_by_mid[int(m)] for m in (b.get("mids") or []) if int(m) in pick_by_mid]
        if not b.get("started") and any(has_pick_game_started(p, now_ny) for p in b_picks_existing):
            b["started"] = True
            print(
                f"[monitor_chao] 🔒 Batch #{b.get('batch_num', 1)} locked for {date_label} "
                f"(at least one pick's game has started)."
            )

    # Assign any new/unassigned today+ picks to the current active unstarted batch, or start a new batch
    assigned_mids: set[int] = {
        int(m) for b in batches for m in (b.get("mids") or [])
    }
    unassigned_picks = [
        p for p in eligible_today_picks
        if p.get("mid") is not None and int(p["mid"]) not in assigned_mids
    ]

    if unassigned_picks:
        if batches and not batches[-1].get("started"):
            active_batch = batches[-1]
            active_batch.setdefault("mids", []).extend(int(p["mid"]) for p in unassigned_picks)
            active_batch["_added_picks"] = True
            print(
                f"[monitor_chao] 🔄 Added {len(unassigned_picks)} new pick(s) to unstarted "
                f"Batch #{active_batch.get('batch_num', 1)} — will re-order all {len(active_batch['mids'])} picks."
            )
        else:
            new_batch_num = len(batches) + 1
            batches.append({
                "batch_num": new_batch_num,
                "started": False,
                "mids": [int(p["mid"]) for p in unassigned_picks],
                "thread_slots": {},
                "sicsports_ts": None,
                "updated_at": now_ny.isoformat(),
                "_is_new": True,
            })
            print(
                f"[monitor_chao] 🆕 Started ordering Batch #{new_batch_num} with "
                f"{len(unassigned_picks)} pick(s) for {date_label}."
            )

    # Also check yesterday's batches in case late-night games just settled (✅ / ❌)
    prev_date_label = (dt.date.fromisoformat(date_label[:10]) - dt.timedelta(days=1)).isoformat()
    date_batches_to_sync: list[tuple[str, list[dict]]] = []
    if not target_date and prev_date_label in state["ordering_batches"]:
        date_batches_to_sync.append((prev_date_label, state["ordering_batches"][prev_date_label]))
    date_batches_to_sync.append((date_label, batches))

    # React ✅ / ❌ on any settled picks in our loaded window (even if from yesterday)
    _react_settled_chao_picks(picks)

    # Process each ordering batch
    for batch_date_lbl, day_batches in date_batches_to_sync:
        is_prev_day = (batch_date_lbl != date_label)
        for b in day_batches:
            b_num = int(b.get("batch_num") or 1)
            b_mids_curr = [int(m) for m in (b.get("mids") or []) if int(m) in pick_by_mid]
            if not b_mids_curr:
                continue

            b_picks = [pick_by_mid[m] for m in b_mids_curr]
            is_locked = bool(b.get("started")) or is_prev_day
            added_picks = bool(b.pop("_added_picks", False) or b.pop("_is_new", False))
            batch_reanalyzed = (not is_prev_day) and any(str(m) in reanalyzed_mids for m in b_mids_curr)
            missing_alerts = (not is_prev_day) and any(str(m) not in state["pick_alerts"] for m in b_mids_curr)

            # Strictly keep current locked order once games start (`is_locked=True`)!
            # Only re-rank Best -> Worst while the batch is still unstarted.
            if not is_locked:
                ranked_b_picks = sorted(b_picks, key=compute_rank_key, reverse=True)
            else:
                ranked_b_picks = b_picks

            ranked_b_mids = [int(p["mid"]) for p in ranked_b_picks]
            order_changed = (ranked_b_mids != b_mids_curr)
            b["mids"] = ranked_b_mids

            # Detect live state or win/loss grade transitions so #sicsports updates ✅ / ❌ in place
            cur_status_sig = "|".join(
                f"{p['mid']}:{int(has_pick_game_started(p, now_ny))}:{p.get('result')}"
                for p in ranked_b_picks
            )
            status_changed = (b.get("status_sig") != cur_status_sig)

            # Group batch picks by #sicsports thread_ts while preserving current order
            by_thread: dict[str, list[dict]] = {}
            for p in ranked_b_picks:
                if p.get("slack_message_id"):
                    ts_str = f"{float(p['slack_message_id']):.6f}"
                    by_thread.setdefault(ts_str, []).append(p)

            b_thread_slots: dict[str, list[str]] = b.setdefault("thread_slots", {})
            thread_summary_permalinks: dict[str, str] = {}
            default_summary_permalink: str | None = None

            if by_thread and not is_prev_day:
                primary_ts = max(by_thread.keys(), key=lambda k: (len(by_thread[k]), float(k)))
                for th_ts in sorted(by_thread.keys(), key=float):
                    th_ranked_picks = by_thread[th_ts]
                    th_mids = [int(p["mid"]) for p in th_ranked_picks]
                    th_dates = sorted({
                        _pick_date_str(p) for p in th_ranked_picks if _pick_date_str(p)
                    })
                    th_date_label = "/".join(d for d in th_dates if d) or batch_date_lbl
                    thread_summary_msg = format_ranked_summary_message(
                        th_ranked_picks,
                        date_label=th_date_label,
                        for_betsy_channel=False,
                        batch_num=b_num,
                        preserve_order=is_locked,
                        now_ny=now_ny,
                    )

                    existing_slots: list[str] = list(b_thread_slots.get(th_ts) or [])
                    desired_slot_count = len(th_ranked_picks) + 1
                    need_thread_cards = (not betsy_only) and (
                        force_post
                        or added_picks
                        or order_changed
                        or batch_reanalyzed
                        or missing_alerts
                        or len(existing_slots) < desired_slot_count
                    )

                    if need_thread_cards:
                        new_slots: list[str] = []
                        for rank_idx, p in enumerate(th_ranked_picks, start=1):
                            slot_idx = rank_idx - 1
                            slot_ts = existing_slots[slot_idx] if slot_idx < len(existing_slots) else None
                            alert_msg = build_chao_pick_alert_message(p, p["alignment"])
                            action_lbl = (
                                f"Editing slot #{rank_idx} (ts={slot_ts})"
                                if slot_ts
                                else f"Posting slot #{rank_idx} to thread_ts={th_ts}"
                            )
                            print(
                                f"\n📨 [monitor_chao] [Batch #{b_num}] {action_lbl} "
                                f"for Rank #{rank_idx} mid={p['mid']} ({p['pick_text']}) in #{rerank_channel}:"
                            )
                            ok, posted_ts = post_to_slack_cmd(
                                alert_msg,
                                channel=rerank_channel,
                                reply_to=th_ts,
                                update_ts=slot_ts,
                                is_alert=True,
                                dry_run=dry_run,
                            )
                            effective_ts = posted_ts or slot_ts
                            if ok and effective_ts:
                                new_slots.append(effective_ts)
                                if not dry_run:
                                    state["pick_alerts"][str(p["mid"])] = {
                                        "pick_text": p["pick_text"],
                                        "thread_ts": th_ts,
                                        "reply_ts": effective_ts,
                                        "batch_num": b_num,
                                        "rank": rank_idx,
                                        "score_gemini": p.get("score_gemini"),
                                        "average_score": p.get("average_score"),
                                        "sent_at": now_ny.isoformat(),
                                    }
                            elif slot_ts:
                                new_slots.append(slot_ts)

                        sum_slot_idx = len(th_ranked_picks)
                        sum_slot_ts = existing_slots[sum_slot_idx] if sum_slot_idx < len(existing_slots) else None
                        ok, summary_reply_ts = post_to_slack_cmd(
                            thread_summary_msg,
                            channel=rerank_channel,
                            reply_to=th_ts,
                            update_ts=sum_slot_ts,
                            is_alert=False,
                            dry_run=dry_run,
                        )
                        effective_sum_ts = summary_reply_ts or sum_slot_ts
                        if ok and effective_sum_ts:
                            new_slots.append(effective_sum_ts)
                            if not dry_run:
                                plink = build_slack_permalink(SICSCORE_CHANNEL_ID, effective_sum_ts, th_ts)
                                state["thread_summaries"][th_ts] = {
                                    "sent_at": now_ny.isoformat(),
                                    "summary_ts": effective_sum_ts,
                                    "permalink": plink,
                                    "mids": th_mids,
                                    "batch_num": b_num,
                                }
                        elif sum_slot_ts:
                            new_slots.append(sum_slot_ts)

                        if not dry_run and new_slots:
                            b_thread_slots[th_ts] = new_slots
                            b["updated_at"] = now_ny.isoformat()
                            save_state(state)
                    elif (not betsy_only) and status_changed and len(existing_slots) >= desired_slot_count:
                        # Update ONLY the neat thread summary slot in place as games start / win / lose
                        sum_slot_ts = existing_slots[len(th_ranked_picks)]
                        post_to_slack_cmd(
                            thread_summary_msg,
                            channel=rerank_channel,
                            reply_to=th_ts,
                            update_ts=sum_slot_ts,
                            is_alert=False,
                            dry_run=dry_run,
                        )

                for th_ts in by_thread:
                    slots_for_th = b_thread_slots.get(th_ts) or []
                    if len(slots_for_th) >= len(by_thread[th_ts]) + 1:
                        sum_ts_for_batch = slots_for_th[len(by_thread[th_ts])]
                        thread_summary_permalinks[th_ts] = build_slack_permalink(
                            SICSCORE_CHANNEL_ID, sum_ts_for_batch, th_ts
                        )
                default_summary_permalink = thread_summary_permalinks.get(primary_ts) or build_slack_permalink(
                    SICSCORE_CHANNEL_ID, primary_ts, primary_ts
                )

            # Post or edit the neat channel-level ranked list in #sicsports ONLY (never #betsy)
            existing_sic_ts = b.get("sicsports_ts")
            if is_prev_day and not existing_sic_ts:
                continue

            need_sic_summary = bool(ranked_b_picks) and (
                betsy_only
                or force_post
                or added_picks
                or order_changed
                or batch_reanalyzed
                or status_changed
                or not existing_sic_ts
            )

            if need_sic_summary:
                sic_summary_msg = format_ranked_summary_message(
                    ranked_b_picks,
                    date_label=batch_date_lbl,
                    for_betsy_channel=True,
                    thread_summary_permalinks=thread_summary_permalinks,
                    default_summary_permalink=default_summary_permalink,
                    batch_num=b_num,
                    preserve_order=is_locked,
                    now_ny=now_ny,
                )
                action_desc = f"Editing existing #sicsports ranked list (ts={existing_sic_ts})" if existing_sic_ts else "Posting neat ranked list to #sicsports"
                print(
                    f"\n📢 [monitor_chao] [Batch #{b_num}] {action_desc} "
                    f"with {len(ranked_b_picks)} pick(s)..."
                )
                ok, posted_sic_ts = post_to_slack_cmd(
                    sic_summary_msg,
                    channel=rerank_channel,
                    reply_to=None,
                    update_ts=existing_sic_ts,
                    is_alert=False,
                    dry_run=dry_run,
                )
                if ok and not dry_run:
                    effective_sic_ts = posted_sic_ts or existing_sic_ts
                    b["sicsports_ts"] = effective_sic_ts
                    b["status_sig"] = cur_status_sig
                    b["updated_at"] = now_ny.isoformat()
                    state["sicsports_summaries"][batch_date_lbl] = {
                        "sent_at": now_ny.isoformat(),
                        "ts": effective_sic_ts,
                        "mids": [int(p["mid"]) for p in ranked_b_picks],
                        "batch_num": b_num,
                    }
                    save_state(state)
            elif status_changed and not dry_run:
                b["status_sig"] = cur_status_sig
                save_state(state)

            if not b.get("started") and any(has_pick_game_started(p, now_ny) for p in ranked_b_picks):
                b["started"] = True
                if not dry_run:
                    save_state(state)

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Monitor Dr. Chao picks, run AI pick pipeline, and post #sicsports thread alerts + neat ranked lists.")
    parser.add_argument("--date", type=str, default=None, help="Target date YYYY-MM-DD (default: recent/today).")
    parser.add_argument("--sport", type=str, default=None, help="Filter picks by sport (e.g. CFB, NBA, NFL).")
    parser.add_argument("--channel", type=str, default=SICSCORE_CHANNEL, help="Slack channel for pick threads (default: sicsports).")
    parser.add_argument("--betsy-channel", type=str, default=SICSCORE_CHANNEL, help="Slack channel for ranked list (default: sicsports only).")
    parser.add_argument("--scrape", action="store_true", help="Run sicscore_picks.py scraper before processing linked picks.")
    parser.add_argument("--force-reanalyze", action="store_true", help="Force re-running AI pick pipeline on all matched picks.")
    parser.add_argument("--force-post", action="store_true", help="Force posting/overwriting Slack thread alerts and summaries even if already sent.")
    parser.add_argument("--betsy-only", action="store_true", help="Only post/update the neat ranked list in #sicsports.")
    parser.add_argument("--providers", type=str, default="openai,gemini,gpt_oss", help="Providers for run_pick_pipeline.py.")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without running models or posting to Slack.")
    args = parser.parse_args()

    return run_chao_monitor(
        target_date=args.date,
        sport=args.sport,
        channel=args.channel,
        betsy_channel=args.betsy_channel,
        scrape_first=args.scrape,
        force_reanalyze=args.force_reanalyze,
        force_post=args.force_post,
        betsy_only=args.betsy_only,
        providers=args.providers,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    sys.exit(main())
