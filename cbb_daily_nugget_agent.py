#!/usr/bin/env python3
"""
cbb_daily_nugget_agent.py
=========================
Daily College Basketball (CBB) Quant Research Nugget, Derivative Spot Reminder,
and AI Handicapper Steering Agent.

Designed to run daily right after `morning_alert_summary.py` (or standalone via CLI):
1. Reflects on prior-year + current-season play-by-play data (3,827 games) for the current
   calendar assimilation phase (Feast Week MTEs -> Dec Over-Correction & Finals Week ->
   Early Conference Play Tip-Off -> Core Conference Play).
2. Scans today's CBB slate (from `sports.data` or ESPN live scoreboard) and flags:
   - Coach 1H/2H Derivative & Live Cash-Out Mismatches (1H Scripted Blitz / 2H Faders vs.
     2H Halftime Adjustment Dominators vs. 1H Over / 2H Under Clamp-Down teams).
   - High-Volume Power-5 vs. Mid-Major / Low-Major Volume-Tier Splits (including the P5
     Buy-Game 1H Spread -> 2H U8 Walk-On Cash-Out/Flip window).
   - 2026-27 Frontcourt Surge Teams (OREB% & Rim Defense jump) and Returning Injured Bigs.
3. Audits this season's AI handicapped CBB predictions (`temp.picks` & `sports_gameanalysissnapshot`)
   separately across Power-5 High-Volume (`gemini-4-neon-xhigh` regime) vs. Mid-Major Low-Volume
   (`gemini-4-hydrogen` regime) to steer AI prompts toward positive-r CBB drivers.
4. Enforces strict zero-memory bias: NEVER reads back yesterday's generated nugget/suggestions.
"""

import argparse
import datetime
import json
import math
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

AGY_BIN = os.environ.get("AGY_BIN") or shutil.which("agy") or os.path.expanduser("~/.local/bin/agy")

# ---------------------------------------------------------------------------
# 1. CBB Team Tier & Empirical Coach / Frontcourt Knowledge Base (N = 3,827 PBP Games)
# ---------------------------------------------------------------------------

POWER_5_TEAMS = {
    "Alabama", "Arkansas", "Auburn", "Florida", "Georgia", "Kentucky", "LSU",
    "Mississippi State", "Missouri", "Oklahoma", "Ole Miss", "South Carolina",
    "Tennessee", "Texas", "Texas A&M", "Vanderbilt",
    "Illinois", "Indiana", "Iowa", "Maryland", "Michigan", "Michigan State",
    "Minnesota", "Nebraska", "Northwestern", "Ohio State", "Oregon", "Penn State",
    "Purdue", "Rutgers", "UCLA", "USC", "Washington", "Wisconsin",
    "Arizona", "Arizona State", "Baylor", "BYU", "Cincinnati", "Colorado",
    "Houston", "Iowa State", "Kansas", "Kansas State", "Oklahoma State",
    "TCU", "Texas Tech", "UCF", "Utah", "West Virginia",
    "Boston College", "California", "Clemson", "Duke", "Florida State",
    "Georgia Tech", "Louisville", "Miami", "NC State", "North Carolina",
    "Notre Dame", "Pittsburgh", "SMU", "Stanford", "Syracuse", "Virginia",
    "Virginia Tech", "Wake Forest",
    "Butler", "UConn", "Creighton", "DePaul", "Georgetown", "Marquette",
    "Providence", "Seton Hall", "St. John's", "Villanova", "Xavier",
    "Gonzaga", "San Diego State", "Memphis",
}

# Archetype A: 1H Scripted Blitz -> 2H Fade Teams (Bet 1H Spread, Cash-Out / Flip Opponent 2H Spread)
COACH_1H_BLITZ_2H_FADE = {
    "San Diego State": {"h1_ats": "20-6 (76.9%)", "h2_ats": "11-15 (42.3%)", "flip_rate": "42.3%", "note": "Elite 1H defensive blitz (+3.81 pts vs exp), offensive stagnation in 2H (-1.72 pts)"},
    "UCLA": {"h1_ats": "19-6 (76.0%)", "h2_ats": "11-14 (44.0%)", "flip_rate": "48.0%", "note": "Cronin press/half-court pressure crushes 1H (+4.26 pts), slows tempo & drops 2H ATS (-1.31 pts)"},
    "VCU": {"h1_ats": "11-4 (73.3%)", "h2_ats": "6-10 (37.5%)", "flip_rate": "43.8%", "note": "Havoc pressure overwhelms ball-handlers in 1H (+4.18 pts); opponents adjust at HT"},
    "Butler": {"h1_ats": "14-9 (60.9%)", "h2_ats": "6-17 (26.1%)", "flip_rate": "47.8%", "note": "Scripted 1H shooting, severe 2H thin-bench fade (-4.60 pts vs 2H expectation)"},
    "Villanova": {"h1_ats": "15-9 (62.5%)", "h2_ats": "9-15 (37.5%)", "flip_rate": "41.7%", "note": "Strong 1H half-court execution (+1.96 pts), sluggish 2H adjustment"},
    "Wright State": {"h1_ats": "11-5 (68.8%)", "h2_ats": "7-9 (43.8%)", "flip_rate": "50.0%", "note": "50% of games cover 1H then lose 2H ATS"},
    "North Texas": {"h1_ats": "9-5 (64.3%)", "h2_ats": "4-10 (28.6%)", "flip_rate": "42.9%", "note": "Slow-pace 1H cover (+3.09 pts), sits on lead in 2H (-2.66 pts)"},
    "Mercyhurst": {"h1_ats": "10-4 (71.4%)", "h2_ats": "5-9 (35.7%)", "flip_rate": "42.9%", "note": "Scrappy 1H execution (+3.25 pts vs exp), wears down in 2H (-1.51 pts)"},
    "Austin Peay": {"h1_ats": "14-7 (66.7%)", "h2_ats": "7-14 (33.3%)", "flip_rate": "42.9%", "note": "1H blitz (+3.50 pts) followed by 2H rotation fatigue (-1.73 pts)"},
    "Northern Kentucky": {"h1_ats": "11-6 (64.7%)", "h2_ats": "4-13 (23.5%)", "flip_rate": "47.1%", "note": "Extreme 2H collapse (-5.50 pts vs 2H market expectation)"},
    "Bethune-Cookman": {"h1_ats": "10-5 (66.7%)", "h2_ats": "7-8 (46.7%)", "flip_rate": "46.7%", "note": "High-energy 1H cover (+4.48 pts vs exp), 2H regression"},
}

# Archetype B: 1H Slow Starter -> 2H Halftime Adjustment Dominators (Wait Out 1H, Buy 2H Live at HT)
COACH_2H_HALFTIME_DOMINATORS = {
    "Xavier": {"h1_ats": "11-12 (47.8%)", "h2_ats": "19-4 (82.6%)", "comeback_rate": "47.8%", "note": "Elite Sean Miller halftime adjustments (+3.27 pts over 2H market expectation)"},
    "Southeast Missouri State": {"h1_ats": "6-11 (35.3%)", "h2_ats": "14-3 (82.4%)", "comeback_rate": "52.9%", "note": "Slow 1H start, crushes 2H spread by +5.67 pts/g"},
    "UNC Wilmington": {"h1_ats": "6-10 (37.5%)", "h2_ats": "11-5 (68.8%)", "comeback_rate": "43.8%", "note": "Deep guard rotation wears opponents down in 2H (+3.07 pts)"},
    "UAB": {"h1_ats": "4-11 (26.7%)", "h2_ats": "10-5 (66.7%)", "comeback_rate": "40.0%", "note": "Classic 1H fade (26.7%) -> Halftime live buy (66.7% 2H ATS, +2.44 pts)"},
    "Kennesaw State": {"h1_ats": "12-11 (52.2%)", "h2_ats": "17-6 (73.9%)", "comeback_rate": "30.4%", "note": "Relentless 2H pace pressure (73.9% 2H ATS)"},
    "James Madison": {"h1_ats": "12-8 (60.0%)", "h2_ats": "14-6 (70.0%)", "comeback_rate": "25.0%", "note": "Deep bench + transition pressure in 2H (+1.95 pts)"},
    "Towson": {"h1_ats": "8-9 (47.1%)", "h2_ats": "12-5 (70.6%)", "comeback_rate": "35.3%", "note": "Physical offensive rebounding & half-court defense grind in 2H"},
}

# Archetype C: 1H Track-Meet Over -> 2H Clamp-Down Under Totals Teams
COACH_1H_OVER_2H_UNDER = {
    "Loyola Chicago": {"h1_over": "47.4%", "h2_under": "15-4 (78.9%)", "note": "Elite 2H defensive half-court lock & slow late clock"},
    "Oklahoma State": {"h1_over": "12-7 (63.2%)", "h2_under": "13-6 (68.4%)", "note": "Fast 1H transition pace, 2H half-court grind"},
    "Creighton": {"h1_over": "52.4%", "h2_under": "14-7 (66.7%)", "note": "Drop-coverage rim protection + zero-foul defense kills 2H bonus points"},
    "Michigan State": {"h1_over": "9-6 (60.0%)", "h2_under": "10-5 (66.7%)", "note": "Izzo 1H early offense -> 2H half-court defensive clamp"},
    "Bradley": {"h1_over": "11-7 (61.1%)", "h2_under": "12-6 (66.7%)", "note": "Hot 1H shooting, methodical 2H clock control"},
    "UCF": {"h1_over": "9-7 (56.2%)", "h2_under": "10-6 (62.5%)", "note": "Athletic length locks down 2H perimeter & paint"},
}

# Archetype D: End-Game (Last 2:30 Trailing 5-12) White-Flag vs. Never-Quit Foul-Frenzy Coaches
COACH_WHITE_FLAG_GIVE_UP = {
    "Northern Arizona": {"wf_rate": "50.0%", "avg_fouls": 2.17, "comb_pts_last_2_5m": 9.5},
    "South Carolina Upstate": {"wf_rate": "57.1%", "avg_fouls": 2.29, "comb_pts_last_2_5m": 12.3},
    "Cal Poly": {"wf_rate": "60.0%", "avg_fouls": 2.00, "comb_pts_last_2_5m": 15.2},
    "Texas": {"wf_rate": "60.0%", "avg_fouls": 2.60, "comb_pts_last_2_5m": 14.8},
    "Pepperdine": {"wf_rate": "50.0%", "avg_fouls": 2.83, "comb_pts_last_2_5m": 15.8},
    "Penn State": {"wf_rate": "40.0%", "avg_fouls": 1.80, "comb_pts_last_2_5m": 11.6},
    "Colorado": {"wf_rate": "42.9%", "avg_fouls": 2.43, "comb_pts_last_2_5m": 13.6},
    "Marquette": {"wf_rate": "40.0%", "avg_fouls": 2.20, "comb_pts_last_2_5m": 16.6},
}

COACH_FOUL_FRENZY_NEVER_QUIT = {
    "Northeastern": {"frenzy_rate": "100.0% (7/7)", "avg_fouls": 5.86, "comb_pts_last_2_5m": 22.6},
    "Montana": {"frenzy_rate": "85.7% (6/7)", "avg_fouls": 6.00, "comb_pts_last_2_5m": 20.1},
    "Saint Francis": {"frenzy_rate": "83.3% (5/6)", "avg_fouls": 4.67, "comb_pts_last_2_5m": 14.7},
    "App State": {"frenzy_rate": "80.0% (4/5)", "avg_fouls": 5.60, "comb_pts_last_2_5m": 21.2},
    "Charlotte": {"frenzy_rate": "80.0% (4/5)", "avg_fouls": 5.00, "comb_pts_last_2_5m": 20.4},
    "Tarleton State": {"frenzy_rate": "80.0% (4/5)", "avg_fouls": 5.00, "comb_pts_last_2_5m": 19.2},
    "South Carolina State": {"frenzy_rate": "80.0% (4/5)", "avg_fouls": 5.40, "comb_pts_last_2_5m": 17.2},
    "Cornell": {"frenzy_rate": "80.0% (4/5)", "avg_fouls": 4.80, "comb_pts_last_2_5m": 15.8},
    "NC State": {"frenzy_rate": "60.0% (3/5)", "avg_fouls": 4.60, "comb_pts_last_2_5m": 19.6},
}

# 2026-27 Frontcourt Rebounding (OREB%) & Rim Protection Surge Teams
FRONTCOURT_SURGE_2026_27 = {
    "LSU": {"oreb_jump": "32.1% -> 38.7% (+6.6%)", "opp_rim": "58.6% -> 42.6%", "blk": 6.8, "ats": "4-0"},
    "Arizona State": {"oreb_jump": "29.1% -> 43.2% (+14.1%)", "opp_rim": "60.3% -> 40.7%", "blk": 4.3, "ats": "3-0"},
    "Boston College": {"oreb_jump": "27.8% -> 43.9% (+16.1%)", "opp_rim": "58.5% -> 47.5%", "blk": 3.3, "ats": "3-0"},
    "Mississippi State": {"oreb_jump": "28.7% -> 42.5% (+13.8%)", "opp_rim": "59.3% -> 44.2%", "blk": 5.0, "ats": "2-1"},
    "Auburn": {"oreb_jump": "35.2% -> 38.5% (+3.3%)", "opp_rim": "62.4% -> 45.2%", "blk": 10.0, "ats": "1-2 (2-1 Under)"},
    "NC State": {"oreb_jump": "24.8% -> 43.9% (+19.1%)", "opp_rim": "59.8% -> 46.9%", "blk": 4.7, "ats": "1-2 (2-1 Under)"},
    "DePaul": {"oreb_jump": "29.0% -> 42.7% (+13.7%)", "opp_rim": "53.3% -> 50.0%", "blk": 7.0, "ats": "2-1"},
    "Wyoming": {"oreb_jump": "35.1% -> 47.6% (+12.5%)", "opp_rim": "62.1% -> 47.1%", "blk": 3.2, "ats": "2-1"},
    "Chattanooga": {"oreb_jump": "20.5% -> 46.9% (+26.4%)", "opp_rim": "58.9% -> 50.0%", "blk": 1.3, "ats": "2-0"},
}

# Returning High-Impact Injured Frontcourt Stars (Nov / Dec 2026 Watchlist)
RETURNING_IMPACT_PLAYERS_WATCHLIST = [
    {"player": "JT Toppin", "team": "Texas Tech", "role": "6'9\" All-American Forward (21.8 PPG, 10.8 RPG)", "window": "Dec / Big 12 Opener (ACL return)", "betting_effect": "Massive +OREB% & 2H paint scoring boost; upgrade Texas Tech ATS & 2H Team Total Over upon activation"},
    {"player": "Eric Reibe", "team": "USC", "role": "7'1\" Transfer Rim-Protecting Center", "window": "Late Nov / Early Dec (Preseason foot injury)", "betting_effect": "Replaces freshman frontcourt stopgaps; immediate USC 1H/FG Under & Rim Defense boost"},
    {"player": "Pharrel Payne", "team": "Maryland", "role": "Physical Interior Center / Rim Anchor", "window": "Active minute-ramp through Nov MTEs", "betting_effect": "Dominant paint deterrence & FTA generation when playing 26+ mins"},
    {"player": "Braden Huff", "team": "Gonzaga", "role": "Hyper-Efficient Interior Big", "window": "Back from knee injury anchoring frontcourt", "betting_effect": "Elite 1H scripted paint efficiency (+65% 2PT)"},
]


def get_seasonal_phase_guidance(dt: datetime.date) -> Dict[str, str]:
    m, d = dt.month, dt.day
    if m == 11 and d <= 14:
        return {
            "phase": "Phase 1: Opening Buy-Games & Whistle Shock (Nov 3–14)",
            "historical_edge": "Full-Game Unders hit 55.0% (429-351, +39.0u); P5 -16+ 1H Spreads hit 56.5% (61.3% in Nov 2026) followed by U8 Walk-On Underdog backdoor (58.7%, 91-64) and U12 Blowout Under (63.0%, 34-20).",
            "upcoming_shift": "Entering Feast Week Neutral MTEs (Nov 15–30) where possessions drop from 71.4 to 66.4 (-5.0 poss/g) and Neutral-Site Unders surge to 56.3% (170-132, +22.6u).",
        }
    if m == 11 and d >= 15:
        return {
            "phase": "Phase 2: Feast Week & Neutral-Court MTEs (Nov 15–30)",
            "historical_edge": "Neutral-Site Full-Game Unders hit 56.3% (170-132, +22.6u, +7.5% ROI; 57.6% when Total >= 145) due to ballroom/arena sightlines and early daytime tip-offs. Pre/Post-MTE 6+ Day Layoff 1H Unders hit 57.6% (76-56). Rested vs B2B/3-in-4d MTE opponents with 1H shot luck >= +4 pts hit 70.6% (12-5) in 2H!",
            "upcoming_shift": "Prepare for the Great Early-December Over-Correction (Dec 1–20): books slash totals after November MTE bricks, causing Full-Game OVERS to surge to 55.8% (364-288) and 62.7% (42-25, +19.7% ROI) when Total <= 142!",
        }
    if m == 12 and d <= 20:
        return {
            "phase": "Phase 3: Post-MTE Over-Correction & Campus Finals Week (Dec 1–20)",
            "historical_edge": "Oddsmakers over-correct totals downward after November: Full-Game OVERS hit 55.8% (364-288, +42.9u) overall and 62.7% (42-25, +19.7% ROI) when Total <= 142!",
            "upcoming_shift": "Starting Dec 21 (Winter Break & Conference Play Tip-Off), Home Underdogs (+1 to +10) flip from 48.1% in Non-Conf to 57.4% (162-120, +27.3u, +9.7% ROI)!",
        }
    if (m == 12 and d >= 21) or (m == 1 and d <= 15):
        return {
            "phase": "Phase 4: Winter Break Empty-Campus & Early Conference Play (Dec 21–Jan 15)",
            "historical_edge": "Conference Home Underdogs (+1 to +10) surge to 57.4% ATS (162-120, +27.3u) as conference familiarity neutralizes talent gaps. 6+ Day Holiday Layoff 1H Unders hit 53.8% (86-74).",
            "upcoming_shift": "Entering Core Conference Grind (Jan 16–Mar 15): 6+ day bye-week 1H Unders (53.3%) and Rested vs Tired 2H live sides (57.1%, 64-48) dominate.",
        }
    return {
        "phase": "Phase 5: Core Conference Grind & Tournament Play (Jan 16–Mar 15)",
        "historical_edge": "Full-Game Unders rebound to 52.3% (Neutral Tourney Unders 54.5%, 220-184); Rested vs Tired 2H live sides hit 57.1% (64-48); 6+ Day Bye 1H Unders hit 53.2% (706-620).",
        "upcoming_shift": "Conference Tournament 3-in-3 fatigue: fade Day-3 legs in the 2nd Half.",
    }


def fetch_todays_cbb_games_espn(dt_str: str) -> List[Dict[str, Any]]:
    """Fallback / live fetcher for today's D1 CBB scoreboard from ESPN."""
    ds = dt_str.replace("-", "")
    url = f"https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard?dates={ds}&groups=50&limit=500"
    out = []
    try:
        r = requests.get(url, timeout=12)
        if r.status_code == 200:
            for ev in r.json().get("events", []):
                comps = ev.get("competitions", [])
                if not comps:
                    continue
                comp = comps[0]
                cs = comp.get("competitors", [])
                if len(cs) != 2:
                    continue
                hc = next((c for c in cs if c.get("homeAway") == "home"), {})
                ac = next((c for c in cs if c.get("homeAway") == "away"), {})
                h_loc = hc.get("team", {}).get("location", "")
                a_loc = ac.get("team", {}).get("location", "")
                odds = (comp.get("odds") or [{}])[0]
                tot = odds.get("overUnder")
                details = odds.get("details", "")
                out.append({
                    "away_team": a_loc,
                    "home_team": h_loc,
                    "neutral_site": bool(comp.get("neutralSite")),
                    "total": tot,
                    "spread_details": details,
                })
    except Exception:
        pass
    return out


def match_slate_triggers(games: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    triggers: Dict[str, List[str]] = defaultdict(list)
    for g in games:
        away = str(g.get("away_team") or "").strip()
        home = str(g.get("home_team") or "").strip()
        matchup = f"{away} @ {home}"

        for tm in (away, home):
            if tm in COACH_1H_BLITZ_2H_FADE:
                info = COACH_1H_BLITZ_2H_FADE[tm]
                triggers["1h_blitz_2h_fade"].append(
                    f"*{matchup}* — *{tm}* is a verified `1H Blitz -> 2H Fade` team (1H ATS: {info['h1_ats']} -> 2H ATS: {info['h2_ats']}, Flip Rate: {info['flip_rate']}). Strategy: Bet {tm} 1H Spread, then Cash Out / Flip Opponent 2H!"
                )
            if tm in COACH_2H_HALFTIME_DOMINATORS:
                info = COACH_2H_HALFTIME_DOMINATORS[tm]
                triggers["2h_halftime_dominators"].append(
                    f"*{matchup}* — *{tm}* is a `2H Halftime Adjustment Dominator` (1H ATS: {info['h1_ats']} -> 2H ATS: {info['h2_ats']}). Strategy: Wait out 1H; buy {tm} live at Halftime if trailing or close!"
                )
            if tm in COACH_1H_OVER_2H_UNDER:
                info = COACH_1H_OVER_2H_UNDER[tm]
                triggers["1h_over_2h_under"].append(
                    f"*{matchup}* — *{tm}* profiles as `1H Track Meet -> 2H Clamp-Down` (1H Over: {info['h1_over']}, 2H Under: {info['h2_under']})."
                )
            if tm in FRONTCOURT_SURGE_2026_27:
                info = FRONTCOURT_SURGE_2026_27[tm]
                triggers["frontcourt_surge"].append(
                    f"*{matchup}* — *{tm}* is a `2026-27 Frontcourt Surge Team` (OREB%: {info['oreb_jump']}, Opp Rim FG%: {info['opp_rim']}, {info['blk']} Blk/g, 26-27 ATS: {info['ats']})."
                )
            if tm in COACH_WHITE_FLAG_GIVE_UP:
                info = COACH_WHITE_FLAG_GIVE_UP[tm]
                triggers["endgame_foul_profile"].append(
                    f"*{matchup}* — 🏳️ *{tm}* is an `Early White-Flag Coach` when trailing 5–12 at 2:30 ({info['wf_rate']} white-flag rate, {info['avg_fouls']} fouls, only {info['comb_pts_last_2_5m']} comb pts in last 2:30 -> Safe for Live Under & Fav cover)."
                )
            if tm in COACH_FOUL_FRENZY_NEVER_QUIT:
                info = COACH_FOUL_FRENZY_NEVER_QUIT[tm]
                triggers["endgame_foul_profile"].append(
                    f"*{matchup}* — 🚨 *{tm}* is a `Never-Quit Foul-Frenzy Coach` when trailing 5–12 at 2:30 ({info['frenzy_rate']} >=4 fouls, {info['avg_fouls']} avg fouls, {info['comb_pts_last_2_5m']} comb pts in last 2:30 -> Stretches 5-pt margins to 9–12 & explodes late Overs!)."
                )
            for wp in RETURNING_IMPACT_PLAYERS_WATCHLIST:
                if wp["team"].lower() == tm.lower():
                    triggers["returning_stars"].append(
                        f"*{matchup}* — Watch *{wp['player']}* ({wp['team']}, {wp['role']}): {wp['betting_effect']}."
                    )

        # Check Power-5 vs Low/Mid-Major Buy-Game
        if home in POWER_5_TEAMS and away not in POWER_5_TEAMS:
            triggers["p5_buy_games"].append(
                f"*{matchup}* — `Power-5 Buy-Game Watch`: If {home} is favored by -16+, P5 1H Spread hits 56.5% (61.3% in Nov '26); if {home} leads by 22+ at 2H U8 (8:00), cash out or take {away} live for the final 8m walk-on window (58.7%) & 2H U12 Under (63.0%)!"
            )

        if g.get("neutral_site"):
            triggers["neutral_mte"].append(
                f"*{matchup}* — `Neutral-Site MTE Game`: Late-Nov Neutral Unders hit 56.3% (170-132, +22.6u) due to arena sightlines & 66.4 pace."
            )

    return triggers


def audit_db_cbb_ai_predictions() -> Optional[Dict[str, Any]]:
    """
    If PostgreSQL `sports` DB is accessible, audits 2026-27 CBB AI predictions in `temp.picks`
    and `sports_gameanalysissnapshot`, split by High-Volume Power-5 vs Mid/Low-Major.
    """
    try:
        import psycopg2
        import psycopg2.extras
        conn = psycopg2.connect(
            os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'"),
            connect_timeout=4,
        )
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute("""
            SELECT p.mid, p.pick_text, p.result, p.score, p.average_score,
                   p.score_openai, p.score_gemini, p.score_claude, p.score_gpt_oss,
                   p.prediction_openai_text, p.prediction_gemini_text, p.prediction_claude_text,
                   d.home_team, d.away_team, d.total_wagered_pk, d.home_score, d.away_score
            FROM temp.picks p
            LEFT JOIN sports.data d ON p.sports_data_id = d.id
            WHERE upper(p.sport) IN ('CBB', 'NCAAB')
              AND p.created_at >= '2026-11-01'
              AND p.result IS NOT NULL
            ORDER BY p.created_at DESC
        """)
        rows = cur.fetchall()
        conn.close()
        if not rows:
            return None

        stats = {
            "total_graded": len(rows),
            "high_vol_p5": {"w": 0, "l": 0},
            "low_vol_mid_major": {"w": 0, "l": 0},
            "models_high_7": defaultdict(lambda: {"w": 0, "l": 0}),
            "cbb_factor_mentions": {"oreb_rim": {"w": 0, "l": 0}, "pace_tempo": {"w": 0, "l": 0}, "generic_narrative_loss": 0},
        }
        for r in rows:
            win = bool(r["result"])
            vol = float(r.get("total_wagered_pk") or 0.0)
            ht = str(r.get("home_team") or "")
            at = str(r.get("away_team") or "")
            is_p5 = vol >= 50000.0 or any(p.lower() in ht.lower() or p.lower() in at.lower() for p in POWER_5_TEAMS)
            bucket = stats["high_vol_p5" if is_p5 else "low_vol_mid_major"]
            bucket["w" if win else "l"] += 1
            for m_key in ("score_openai", "score_gemini", "score_claude", "score_gpt_oss"):
                sc = r.get(m_key)
                if sc is not None and float(sc) >= 7.0:
                    stats["models_high_7"][m_key]["w" if win else "l"] += 1
            comb_txt = " ".join(
                str(r.get(tk) or "")
                for tk in ("prediction_gemini_text", "prediction_openai_text", "prediction_claude_text")
            ).lower()
            if comb_txt:
                if any(w in comb_txt for w in ("offensive rebound", "oreb", "rim protection", "shot block", "free throw rate")):
                    stats["cbb_factor_mentions"]["oreb_rim"]["w" if win else "l"] += 1
                if any(w in comb_txt for w in ("tempo", "pace", "possessions")):
                    stats["cbb_factor_mentions"]["pace_tempo"]["w" if win else "l"] += 1
                if not win and not any(w in comb_txt for w in ("rebound", "oreb", "rim", "foul", "continuity", "portal")):
                    stats["cbb_factor_mentions"]["generic_narrative_loss"] += 1
        return stats
    except Exception:
        return None


def build_daily_nugget_message(target_date: datetime.date) -> str:
    dt_str = target_date.strftime("%Y-%m-%d")
    phase_info = get_seasonal_phase_guidance(target_date)
    games = fetch_todays_cbb_games_espn(dt_str)
    triggers = match_slate_triggers(games)
    ai_audit = audit_db_cbb_ai_predictions()

    lines = [
        f"🏀 *DAILY CBB QUANT RESEARCH NUGGET & DERIVATIVE SPOTTER ({dt_str})*",
        f"• *Current Assimilation Stage:* `{phase_info['phase']}`",
        f"• *Historical Phase Edge (3,827 PBP Games):* {phase_info['historical_edge']}",
        f"• *What's Coming Next:* {phase_info['upcoming_shift']}",
    ]

    if triggers["1h_blitz_2h_fade"]:
        lines.append("\n⚡ *Today's 1H Scripted Blitz -> 2H Fade Coach Spots (Bet 1H / Flip or Cash-Out 2H):*")
        for item in triggers["1h_blitz_2h_fade"][:4]:
            lines.append(f"  ◦ {item}")

    if triggers["2h_halftime_dominators"]:
        lines.append("\n🔥 *Today's 2H Halftime-Adjustment Dominators (Wait Out 1H -> Buy 2H Live at HT):*")
        for item in triggers["2h_halftime_dominators"][:4]:
            lines.append(f"  ◦ {item}")

    if triggers["1h_over_2h_under"]:
        lines.append("\n📉 *Today's 1H Over -> 2H Clamp-Down Under Total Derivative Spots:*")
        for item in triggers["1h_over_2h_under"][:3]:
            lines.append(f"  ◦ {item}")

    if triggers["frontcourt_surge"] or triggers["returning_stars"]:
        lines.append("\n🛡️ *Frontcourt OREB% / Rim-Defense Surge & Returning Impact Bigs on Today's Slate:*")
        for item in (triggers["frontcourt_surge"] + triggers["returning_stars"])[:5]:
            lines.append(f"  ◦ {item}")

    if triggers["p5_buy_games"]:
        lines.append("\n💰 *High-Volume Power-5 Buy-Game 1H Blitz & U8 Cash-Out Watch:*")
        for item in triggers["p5_buy_games"][:3]:
            lines.append(f"  ◦ {item}")

    if triggers["endgame_foul_profile"]:
        lines.append("\n⏱️ *End-Game (Last 2:30) Coach Foul-Frenzy vs. White-Flag Profiles on Today's Slate:*")
        for item in triggers["endgame_foul_profile"][:4]:
            lines.append(f"  ◦ {item}")

    lines.append(
        "\n🎯 *Key-Number (5.5–8.5) Halftime Live Middle Reminder (`27/94` Double-Win Rate = `28.7%`, `+45.0u`, `+23.9%` ROI):*\n"
        "  ◦ Whenever you hold a Pre-Game Underdog at `+6.0 to +10.5` and they lead by `1–6` pts at Halftime while the Favorite won `1H xPts >= 0`, "
        "buy the Live Favorite (`-1.5 to -4.5`)! `39.5%` of games within 1–5 pts at 2:30 finish in the `5–9` pt foul zone — hitting BOTH bets `28.7%` of the time with ZERO 2-leg losses!"
    )

    lines.append(
        "\n🧠 *AI CBB Capper Steering (`Neon` Power-5 vs. `Hydrogen` Mid-Major Regime):*\n"
        "  ◦ *Power-5 / High-Volume (`gemini-4-neon-xhigh`):* Fade public-inflated big-brand favorites pre-game (`47.2%` ATS), "
        "buy trailing P5 favorites `-4 to -12` at Halftime when `1H xPts >= 0` (`56.2%` 2H ATS), and penalize uncohesive transfer-portal rosters.\n"
        "  ◦ *Mid-Major / Low-Major (`gemini-4-hydrogen-high`):* Weight returning minutes continuity, `OREB% + FTA/FGA` interior physicality "
        "(`61.2%` 2H comeback rate when trailing 1–8 at HT with `+3 OREB` & `+4 FTA`), and 3-in-4d MTE fatigue (`70.6%` fade in 2H)."
    )

    if ai_audit:
        p5_w, p5_l = ai_audit["high_vol_p5"]["w"], ai_audit["high_vol_p5"]["l"]
        mm_w, mm_l = ai_audit["low_vol_mid_major"]["w"], ai_audit["low_vol_mid_major"]["l"]
        lines.append(
            f"  ◦ *2026-27 Graded CBB AI Split:* Power-5 High-Vol `{p5_w}-{p5_l}` vs. Mid/Low-Major `{mm_w}-{mm_l}` (Total N={ai_audit['total_graded']})."
        )

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Daily CBB Quant Research Nugget & AI Steering Agent")
    parser.add_argument("--date", type=str, default=None, help="Target date YYYY-MM-DD (default: today)")
    parser.add_argument("--post-slack", action="store_true", help="Post the daily nugget to Slack (#cbb)")
    parser.add_argument("--channel", type=str, default="cbb", help="Slack channel name (default: cbb)")
    args = parser.parse_args()

    target_dt = (
        datetime.datetime.strptime(args.date, "%Y-%m-%d").date()
        if args.date
        else datetime.date.today()
    )
    msg = build_daily_nugget_message(target_dt)
    print(msg)

    if args.post_slack:
        import post_slack
        post_slack.main([msg, "-c", args.channel])


if __name__ == "__main__":
    main()
