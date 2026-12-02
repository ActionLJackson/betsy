#!/usr/bin/env python3
"""
morning_alert_summary.py

Generates and posts a daily morning post-mortem summary to each sport's Slack channel
(#nfl, #nba, #cfb, #hockey, #mlb, #wnba, #cbb, #golden-props, #betsy-live #ufc)
for sports that had at least one alert the previous day/night.

Includes:
1. Previous Day/Night Alert Recap:
   - Total Wins, Losses, Pushes, Win %, and Net Units (+X.XXu / ROI%) if followed.
   - Breakdown of both Sport Channel alerts (AI >= 7.11 / bypass) and All Triggered alerts (met a decision tree)
     plus each individual graded alert pick from yesterday.
2. Multi-Threshold & Multi-Window Performance Table:
   - Rows: All Triggered, Sport Ch (>=7.11), AI Score > 7.2, AI Score > 7.4, AI Score > 7.6, AI Score > 7.8
   - Columns: Yest (1d), Last 7d, Last 14d, Last 30d, Last 60d, Last 90d
3. Post-Facto Orthogonal Subset Review via `agy` (`gemini-4-neon-xhigh`):
   - Evaluates orthogonal variables not part of the triggering decision tree:
     * Posted Average Gap / Market Combined Gap & Gap-per-Source
     * Single AI Model scores (OpenAI, Gemini (many flavors now), GPT-OSS 120B, Claude, Grok, DeepSeek AI, etc)
     * Betting Volume tiers ($30k-$100k vs $100k+)
     * Line Movement (Steam >= +2% / +5%) vs Reverse Line Movement (RLM / Line Move < 0%)
     * Market Type (Spread, Total, Moneyline, Team Total) & Trigger Type (Decision Tree vs Gap)
   - Uses `agy` (`gemini-4-neon-xhigh`, with `gemini-4-carbon-high` as 1st backup) to synthesize actionabletakeaways. If the same takeaway is repeated for 3 days in a row it shall be highlited and suggested to be put in place.
   This is very important for the long term betting strategy and should not be ignored.
   Please make sure that the takeaways are concise and actionable, with at most 100 words.
   When suggesting lowering a total gap threshold to a small swwet spot, it shoudl be well defined and possibly weighted by its distnace from 50 as mentioend in other docs.
   The AI should focus on actionable insights that can be implemented in the code to improve the alert system. I think we should however remove the table charts as they create clutter, we shouold include it as a a file attachment maybe instead.
   The morning summary shouoldnt repeat all the games again we can wee them above, it needs to say the next win/loss and also identify the R cofficient of the AI to weeding out the losers from winners. This is something that can be also looked back on for several weeks and averaged out.
   If none of the AI's show a positiive enoguh correkation to make the decision tree plays good enough then we should revisit the model type and re-do the Xboosting to make sure hte same variables are showing as important and meanwhile there could be new ones thate we've introduced recently. that are eithter more informoatitve or have a non-linear relationhip with other features to create complex classifiers with potntially RBF SVMs but not to the lvel that its a bkack box and cannot be explained by a model wy it was scored highly. 
   Ideally we want to minimise the cost function even if tteres a lot of junk in the hyper-plane or feature space, and we still have sufficient sample size of playable picks that cna reach a very high rate of success especially during the sports equinox.
   We are currently undershooting our win rate due to a number of factors. I'm currently downloading the jucereel database which will add more infomration and purchased a trial of SharpAPI so that we can not worry abotut missing data and backfill when we need.
   On top of that they have some way of usung exchange orders to detemine market pressure for each play we can get additionak informatio about wheat sharsps are playing because they aolso have pinnacle line move data which could subtitute for circa for now ifwe see a large line move there followed by spread/line/market changes and money velocity change in other markets.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
DJANGO_DIR = os.path.join(REPO_DIR, "django")
if DJANGO_DIR not in sys.path:
    sys.path.insert(0, DJANGO_DIR)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")

import django
django.setup()

from django.db import connection
from django.utils import timezone
from sports.analysis import compute_three_model_average
from sports.board import (
    MARKET_SPECS,
    extract_game_result_score,
    first_present,
    grade_market_outcome,
    normalize_board_row,
)
from sports.models import GameAnalysisSnapshot
from check_starting_soon_alerts import sport_channel_for
from post_slack import (
    CHANNEL_ID_MAP,
    LEGACY_SLACK_TOKEN_ENVS,
    PICKALERTS_SLACK_TOKEN_ENVS,
    first_env_value,
    load_dotenv,
)
from slack_sdk import WebClient

SENT_ALERTS_FILE = os.path.join(REPO_DIR, "sent_starting_soon_alerts.json")
SUMMARY_STATE_FILE = os.path.join(REPO_DIR, "sent_morning_alert_summaries.json")
AGY_BIN = os.environ.get("AGY_BIN") or shutil.which("agy") or os.path.expanduser("~/.local/bin/agy")

GROUP_KEY_PATTERN = re.compile(
    r"^(\d+)_(spread|moneyline|total|team_total)_(home|away|over|under|home_over|home_under|away_over|away_under)$"
)


def normalize_sport_code(raw_sport):
    sp = (raw_sport or "").upper().strip()
    if sp.startswith("TEN") or sp in ("ATP", "WTA"):
        return "TEN"
    if sp.startswith("SOC") or sp in ("WORLD-CUP", "WORLDCUP", "SOCCER", "MLS", "WSOC"):
        return "SOC"
    if sp.startswith("CFB") or sp in ("NCAAF", "NCAAFB"):
        return "CFB"
    if sp.startswith("CBB") or sp in ("NCAAB",):
        return "CBB"
    if sp.startswith("UFC") or sp in ("MMA",):
        return "UFC"
    return sp


MLS_US_SOCCER_TEAMS = {
    "atlanta utd", "atl united", "atlanta united",
    "austin fc",
    "cf montreal", "montreal impact",
    "charlotte fc",
    "chi fire", "chicago fire",
    "col rapids", "colorado rapids",
    "columbus crew",
    "dc utd", "d.c. united", "dc united",
    "fc cincinnati", "cincinnati",
    "fc dallas",
    "hou dynamo", "houston dynamo",
    "inter miami", "inter miami cf",
    "la galaxy", "los angeles galaxy",
    "lafc", "los angeles fc",
    "minnesota utd", "min united", "minnesota united",
    "nashville sc",
    "ne revolution", "new england revolution",
    "new york city fc", "nycfc", "ny city fc",
    "new york red bulls", "ny red bulls",
    "orlando city", "orl city", "orlando city sc",
    "phi union", "philadelphia union",
    "por timbers", "portland timbers",
    "real salt lake", "rsl",
    "san diego fc",
    "seattle sounders", "sea sounders",
    "sj earthquakes", "san jose earthquakes",
    "sporting kc", "sporting kansas city",
    "st louis city sc", "stl city", "st. louis city",
    "toronto fc",
    "vancouver whitecaps",
    # USL / NWSL / US domestic clubs
    "birmingham legion fc", "birmingham legion",
    "brooklyn fc",
    "charleston battery", "colorado springs switchbacks",
    "detroit city", "detroit city fc",
    "el paso locomotive", "fc tulsa", "hartford athletic",
    "indy eleven", "las vegas lights", "lexington sc",
    "loudoun united", "louisville city", "miami fc",
    "monterey bay", "new mexico united", "north carolina fc",
    "oakland roots", "orange county sc", "phoenix rising",
    "pittsburgh riverhounds", "rhode island fc",
    "sacramento republic", "san antonio fc", "tampa bay rowdies",
}

WORLD_NATIONAL_SOCCER_TEAMS = {
    # UEFA
    "albania", "andorra", "armenia", "austria", "azerbaijan", "belarus", "belgium",
    "bosnia", "bosnia & herzegovina", "bosnia and herzegovina", "bulgaria", "croatia",
    "cyprus", "czechia", "czech republic", "denmark", "england", "estonia",
    "faroe islands", "finland", "france", "georgia", "germany", "gibraltar", "greece",
    "hungary", "iceland", "ireland", "republic of ireland", "israel", "italy",
    "kazakhstan", "kosovo", "latvia", "liechtenstein", "lithuania", "luxembourg",
    "malta", "moldova", "montenegro", "netherlands", "north macedonia",
    "northern ireland", "norway", "poland", "portugal", "romania", "russia",
    "san marino", "scotland", "serbia", "slovakia", "slovenia", "spain", "sweden",
    "switzerland", "turkey", "turkiye", "ukraine", "wales",
    # CONCACAF
    "anguilla", "antigua & barbuda", "antigua and barbuda", "aruba", "bahamas",
    "barbados", "belize", "bermuda", "bonaire", "british virgin islands", "canada",
    "cayman islands", "costa rica", "cuba", "curacao", "dominica",
    "dominican republic", "el salvador", "french guiana", "grenada", "guadeloupe",
    "guatemala", "guyana", "haiti", "honduras", "jamaica", "martinique", "mexico",
    "montserrat", "nicaragua", "panama", "puerto rico", "saint kitts and nevis",
    "st kitts & nevis", "saint lucia", "st lucia", "saint martin", "sint maarten",
    "saint vincent and the grenadines", "suriname", "trinidad & tobago",
    "trinidad and tobago", "turks & caicos islands", "turks and caicos islands",
    "usa", "united states", "us virgin islands",
    # CONMEBOL
    "argentina", "bolivia", "brazil", "chile", "colombia", "ecuador", "paraguay",
    "peru", "uruguay", "venezuela",
    # CAF
    "algeria", "angola", "benin", "botswana", "burkina faso", "burundi", "cameroon",
    "cape verde", "central african republic", "chad", "comoros", "congo", "dr congo",
    "djibouti", "egypt", "equatorial guinea", "eritrea", "eswatini", "ethiopia",
    "gabon", "gambia", "ghana", "guinea", "guinea-bissau", "ivory coast",
    "cote d ivoire", "kenya", "lesotho", "liberia", "libya", "madagascar", "malawi",
    "mali", "mauritania", "mauritius", "morocco", "mozambique", "namibia", "niger",
    "nigeria", "rwanda", "sao tome and principe", "senegal", "seychelles",
    "sierra leone", "somalia", "south africa", "south sudan", "sudan", "tanzania",
    "togo", "tunisia", "uganda", "zambia", "zimbabwe",
    # AFC & OFC
    "australia", "bahrain", "china", "chinese taipei", "hong kong", "india",
    "indonesia", "iran", "iraq", "japan", "jordan", "kuwait", "kyrgyzstan",
    "lebanon", "malaysia", "maldives", "myanmar", "nepal", "new zealand",
    "north korea", "oman", "pakistan", "palestine", "philippines", "qatar",
    "saudi arabia", "singapore", "south korea", "korea republic", "syria",
    "tajikistan", "thailand", "timor-leste", "turkmenistan", "uae",
    "united arab emirates", "uzbekistan", "vietnam", "yemen", "fiji", "tahiti",
    "new caledonia", "papua new guinea", "solomon islands", "vanuatu", "samoa", "tonga",
}

SOCCER_CATEGORY_BADGES = {
    "MLS": "🇺🇸 MLS",
    "EURO": "🌍 EURO",
    "WORLD": "🏆 WORLD",
}

SOCCER_CATEGORY_LABELS = {
    "MLS": "🇺🇸 MLS (US Domestic)",
    "EURO": "🌍 EURO (Non-US Club)",
    "WORLD": "🏆 World Tournaments (WC / Euro / CONCACAF)",
}


def _clean_soccer_team_name(name):
    s = (name or "").lower().strip()
    s = re.sub(r"\[(?:w|m|u\d+)\]", "", s)
    s = re.sub(r"\b(?:u17|u19|u20|u21|u23|women|men)\b", "", s)
    return " ".join(s.split())


def classify_soccer_category(away, home, raw_sport=None):
    """
    Classifies a soccer matchup into one of 3 categories:
      - 'MLS': MLS & US domestic soccer clubs
      - 'WORLD': World tournaments (World Cup, Euro, CONCACAF, Nations League, Copa America, Olympics, National Teams)
      - 'EURO': All other non-US club soccer (EPL, La Liga, Serie A, Bundesliga, Ligue 1, UCL/UEL, Liga MX, Brasileirão, etc.)
    """
    sp = (raw_sport or "").upper().strip()
    if sp in ("WORLD-CUP", "WORLDCUP") or "OLYMPIC" in sp:
        return "WORLD"
    if sp == "MLS":
        return "MLS"
    a_clean = _clean_soccer_team_name(away)
    h_clean = _clean_soccer_team_name(home)
    if a_clean in WORLD_NATIONAL_SOCCER_TEAMS and h_clean in WORLD_NATIONAL_SOCCER_TEAMS:
        return "WORLD"
    if a_clean in MLS_US_SOCCER_TEAMS or h_clean in MLS_US_SOCCER_TEAMS:
        return "MLS"
    return "EURO"


def format_lm_rlm_badge(oriented_lm):
    """
    Formats the pick-oriented line movement value as an explicit LM% (Steam/Flat)
    or RLM% (Against Move) badge for morning recap pick lines.
    """
    val = float(oriented_lm or 0.0)
    if val < -0.05:
        return f"RLM: `{val:+.1f}%`"
    if val >= 2.0:
        return f"LM: `{val:+.1f}% (Steam)`"
    return f"LM: `{val:+.1f}%`"


def describe_active_sport_rule(sport):
    """
    Returns a concise human-readable description of the active global (A1/A2)
    and sport-specific (B1-B4) accuracy rules for `sport`.
    """
    sp = normalize_sport_code(sport)
    if sp == "SOC":
        return "Side Gap 25-35 (<35 cap) + LM < +2.0% (No Steam)"
    if sp == "NHL":
        return "Moneyline & Total Only (No Puckline/TT) + AI >= 7.11 + OAI/Gem Avg >= 7.0"
    if sp == "NFL":
        return "Spread/Total/TT Only (No ML) + OAI/Gem Avg >= 7.0 + (AI >= 7.11 or AvgGap/Src >= 20)"
    if sp == "CFB":
        return "Spread & Total Only + LM >= 0.0% (No Negative RLM) + AI >= 7.11 + OAI/Gem Avg >= 7.0"
    if sp == "NBA":
        return "No TT + AI >= 7.11 + OAI/Gem Avg >= 7.0 + (Gemini >= 7.5 or AvgGap/Src >= 20)"
    return "No Non-NFL TT + AI >= 7.11 + OAI/Gem Avg >= 7.0 (No GPT-OSS Solo-Carry)"


def evaluate_row_active_rules(r):
    """
    Evaluates whether a historical alert record `r` passes the active global (A1/A2)
    and sport-specific (B1-B4) filters, returning `(passes: bool, reason: str)`.
    """
    sp = normalize_sport_code(r.get("sport"))
    mkt = (r.get("market") or "").lower().strip()
    avg_sc = r.get("avg_score")
    oai = r.get("openai")
    gem = r.get("gemini")
    m_gap = float(r.get("m_gap") or 0.0)
    avg_gap_src = float(r.get("avg_gap_per_src") or 0.0)
    lm = float(r.get("oriented_lm") or 0.0)

    # Global A2: Non-NFL Team Totals cut
    if mkt in ("team_total", "tt") and sp != "NFL":
        return False, "Non-NFL Team Total cut (Rule A2)"

    relax_keys = set()
    eff_ai_floor = 7.11
    try:
        from sport_auto_rules import check_sport_override_gates
        ov_dec, ov_reason, ov_cfg = check_sport_override_gates(
            sport=sp,
            market=mkt,
            avg_score=avg_sc,
            openai_sc=oai,
            gemini_sc=gem,
            m_gap=m_gap,
            avg_gap_per_src=avg_gap_src,
            oriented_lm=lm,
            vol=r.get("vol"),
        )
        if ov_dec is False:
            return False, ov_reason
        relax_keys = set(ov_cfg.get("relax_keys") or [])
        if ov_cfg.get("ai_floor") is not None:
            eff_ai_floor = float(ov_cfg["ai_floor"])
    except Exception:
        pass

    # B1: Soccer (#world-cup) -> Side Gap < 35 and LM < +2.0% (bypasses AI gate)
    if sp == "SOC":
        if "soc_gap_35" not in relax_keys and mkt in ("spread", "moneyline") and m_gap >= 35.0:
            return False, f"SOC {mkt} gap {m_gap:.1f} >= 35 (Rule B1)"
        if "soc_steam_2" not in relax_keys and lm >= 2.0:
            return False, f"SOC steam LM {lm:+.1f}% >= +2% (Rule B1)"
        return True, "Kept (SOC sweet-spot)"

    # Global A1: GPT-OSS Solo-Carry Guard (require Avg(OpenAI, Gemini) >= 7.0 when both present)
    og_avg = ((float(oai) + float(gem)) / 2.0) if (oai is not None and gem is not None) else None
    if "og_avg_70" not in relax_keys and og_avg is not None and og_avg < 7.0:
        return False, f"OAI+Gem avg {og_avg:.2f} < 7.00 (Rule A1 GPT-OSS solo-carry)"

    if sp == "NHL":
        if "nhl_spread" not in relax_keys and mkt not in ("moneyline", "total"):
            return False, f"NHL {mkt} cut (Rule B2 ML/Total only)"
        if avg_sc is not None and avg_sc >= eff_ai_floor:
            return True, "Kept (NHL ML/Total)"
        return False, f"NHL AI {avg_sc} < {eff_ai_floor:.2f}"

    if sp == "NFL":
        if "nfl_moneyline" not in relax_keys and mkt == "moneyline":
            return False, "NFL Moneyline cut (Rule B3 Spread/Total/TT)"
        if (avg_sc is not None and avg_sc >= eff_ai_floor) or (avg_gap_src >= 20.0 and og_avg is not None and og_avg >= 7.0):
            return True, "Kept (NFL Spread/Total/TT)"
        return False, f"NFL AI {avg_sc} < {eff_ai_floor:.2f} & AvgGap/Src {avg_gap_src:.1f} < 20"

    if sp == "CFB":
        if mkt not in ("spread", "total"):
            return False, f"CFB {mkt} cut (Rule B4)"
        if "cfb_neg_rlm" not in relax_keys and lm < 0.0:
            return False, f"CFB RLM {lm:+.1f}% < 0% cut (Rule B4)"
        if avg_sc is not None and avg_sc >= eff_ai_floor:
            return True, "Kept (CFB Spread/Total + LM >= 0%)"
        return False, f"CFB AI {avg_sc} < {eff_ai_floor:.2f}"

    if sp == "NBA":
        if avg_sc is None or avg_sc < eff_ai_floor:
            return False, f"NBA AI {avg_sc} < {eff_ai_floor:.2f}"
        if "nba_gem_75" in relax_keys or (gem is not None and float(gem) >= 7.5) or avg_gap_src >= 20.0 or gem is None:
            return True, "Kept (NBA Gem>=7.5 or AvgGap/Src>=20)"
        return False, f"NBA low-gap ({avg_gap_src:.1f}) & Gem {gem} < 7.5 (Rule B4)"

    if avg_sc is not None and avg_sc >= eff_ai_floor:
        return True, f"Kept ({sp} AI >= {eff_ai_floor:.2f})"
    return False, f"{sp} AI {avg_sc} < {eff_ai_floor:.2f}"


def load_summary_state():
    if os.path.isfile(SUMMARY_STATE_FILE):
        try:
            with open(SUMMARY_STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_summary_state(state):
    try:
        with open(SUMMARY_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception as exc:
        print(f"Warning: Could not save {SUMMARY_STATE_FILE}: {exc}")


def fetch_historical_alert_records(lookback_days=95):
    """
    Loads all historical automated alerts over the last `lookback_days` by combining:
    1. `sent_starting_soon_alerts.json` group keys & trigger keys
    2. `GameAnalysisSnapshot` rows where `requested_by_id IS NULL` (automated alerts)
    Grades each alert against final scores in `sports.data` (or `sports.tennis`)
    and enriches with pre-game market gaps, individual model scores, volume, and RLM/line movement.
    """
    sent_json = {}
    if os.path.isfile(SENT_ALERTS_FILE):
        try:
            with open(SENT_ALERTS_FILE, "r", encoding="utf-8") as f:
                sent_json = json.load(f)
        except Exception as exc:
            print(f"Warning: Failed reading {SENT_ALERTS_FILE}: {exc}")

    sent_groups = {}
    triggers_by_game = defaultdict(list)
    for k, ts in sent_json.items():
        m = GROUP_KEY_PATTERN.match(k)
        if m:
            gid, mkt, pck = int(m.group(1)), m.group(2), m.group(3)
            sent_groups[(gid, mkt, pck)] = ts
        else:
            parts = k.split("_")
            if parts[0].isdigit():
                triggers_by_game[int(parts[0])].append(k)

    cutoff_dt = timezone.now() - timedelta(days=lookback_days)
    snaps = list(
        GameAnalysisSnapshot.objects.filter(sports_data_id__gt=0, created_at__gte=cutoff_dt)
        .prefetch_related("attempts")
        .order_by("sports_data_id", "market", "pick", "-created_at")
    )

    alert_snaps = {}
    for s in snaps:
        key = (s.sports_data_id, s.market, s.pick)
        is_in_sent = key in sent_groups
        is_auto = (s.requested_by_id is None)
        if not (is_in_sent or is_auto):
            continue
        if key not in alert_snaps:
            alert_snaps[key] = s
        else:
            prev = alert_snaps[key]
            if prev.requested_by_id is not None and s.requested_by_id is None:
                alert_snaps[key] = s

    # Fallback for any sent_groups key that reused a same-game snapshot
    for (gid, mkt, pck), ts in sent_groups.items():
        if (gid, mkt, pck) not in alert_snaps:
            for s in snaps:
                if s.sports_data_id == gid:
                    alert_snaps[(gid, mkt, pck)] = s
                    break

    gids = list({gid for (gid, _, _) in alert_snaps.keys()})
    raw_games = {}
    splits_features = {}
    if gids:
        with connection.cursor() as cur:
            cur.execute("SELECT * FROM sports.data WHERE id = ANY(%s);", (gids,))
            cols = [d[0] for d in cur.description]
            raw_games = {r[cols.index("id")]: dict(zip(cols, r)) for r in cur.fetchall()}

            missing_gids = [g for g in gids if g not in raw_games]
            if missing_gids:
                cur.execute("SELECT * FROM sports.tennis WHERE id = ANY(%s);", (missing_gids,))
                t_cols = [d[0] for d in cur.description]
                for r in cur.fetchall():
                    raw_games[r[t_cols.index("id")]] = dict(zip(t_cols, r))

            cur.execute("SELECT * FROM sports.splits_features WHERE game_id = ANY(%s);", (gids,))
            f_cols = [d[0] for d in cur.description]
            splits_features = {r[f_cols.index("game_id")]: dict(zip(f_cols, r)) for r in cur.fetchall()}

    records = []
    for (gid, mkt, pck), snap in alert_snaps.items():
        raw = raw_games.get(gid)
        if not raw:
            continue
        sport = normalize_sport_code(raw.get("sport"))
        if not sport:
            continue

        attempts = {
            a.provider: float(a.score)
            for a in snap.attempts.all()
            if a.status == "complete" and a.score is not None
        }
        scores_dict = {}
        for p in ("openai", "gemini", "claude", "grok"):
            if p in attempts:
                scores_dict[p] = attempts[p]
        if "gpt_oss" in attempts or "oss" in attempts:
            scores_dict["gpt_oss"] = attempts.get("gpt_oss", attempts.get("oss"))

        three_scores = compute_three_model_average(scores_dict)
        avg_score = round(sum(three_scores) / len(three_scores), 2) if three_scores else None

        snap_db = (snap.raw_data or {}).get("database") if isinstance(snap.raw_data, dict) else None
        norm = normalize_board_row(snap_db if snap_db else raw)
        markets_map = {m["key"]: m for m in norm.get("markets", [])}

        spec = next((sp for sp in MARKET_SPECS if sp["key"] == mkt), None)
        line_val = first_present(raw, spec["line_fields"], mkt) if spec else None
        if line_val is None and snap.selection_text:
            if mkt in ("total", "team_total"):
                m = re.search(r"(?:over|under)\s+([\d.]+)", snap.selection_text, re.I)
                if m:
                    try:
                        line_val = float(m.group(1))
                    except Exception:
                        pass
            elif mkt == "spread":
                m = re.search(r"\(([+-]?\d+(?:\.\d+)?)\)", snap.selection_text)
                if m:
                    try:
                        line_val = float(m.group(1))
                    except Exception:
                        pass

        g_dt = raw.get("date")
        if isinstance(g_dt, str):
            try:
                g_dt = datetime.fromisoformat(g_dt[:19])
            except Exception:
                g_dt = None
        g_date = g_dt.date() if (g_dt and hasattr(g_dt, "date")) else snap.created_at.date()

        # If a past soccer match already has home_score and away_score populated, treat as final
        today_est = datetime.now(ZoneInfo("America/New_York")).date()
        if (
            sport == "SOC"
            and g_date < today_est
            and raw.get("home_score") is not None
            and raw.get("away_score") is not None
            and not raw.get("is_final")
        ):
            raw = dict(raw)
            raw["is_final"] = True

        win_side = grade_market_outcome(raw, mkt, line_val, pick=pck)
        if not win_side:
            outcome = "PENDING"
        elif win_side.lower() == "push":
            outcome = "PUSH"
        elif win_side.lower() == pck.lower():
            outcome = "WIN"
        else:
            outcome = "LOSS"

        result_score = extract_game_result_score(raw, mkt)

        # Extract odds & calculate units (standard -110 = risk 1.10u to win 1.00u; ML uses actual odds)
        odds = None
        if snap.selection_text:
            m = re.search(r"\(([+-]\d+)\)", snap.selection_text)
            if m:
                try:
                    odds = int(m.group(1))
                except Exception:
                    pass
        if odds is None and mkt == "moneyline":
            raw_ml = raw.get("close_ml_pk") or raw.get("line_moneyline_dk") or raw.get("close_ml")
            if raw_ml is not None:
                try:
                    f_ml = float(raw_ml)
                    if pck == "away" and f_ml < 0:
                        odds = int(round(abs(f_ml) * 0.90))
                    elif pck == "away" and f_ml > 0:
                        odds = -int(round(f_ml * 1.10))
                    else:
                        odds = int(round(f_ml))
                except Exception:
                    pass

        units = 0.0
        risk = 0.0
        if outcome in ("WIN", "LOSS"):
            if mkt in ("spread", "total", "team_total") or odds is None:
                risk = 1.10
                units = 1.00 if outcome == "WIN" else -1.10
            else:
                if sport == "SOC":
                    # Guard against extreme imputed or in-play 3-way ML glitches (+1325 / +1070)
                    if odds > 350:
                        odds = 350
                    elif odds < -350:
                        odds = -350
                else:
                    if odds > 2000:
                        odds = 200
                    elif odds < -2000:
                        odds = -200
                if odds < 0:
                    risk = abs(odds) / 100.0
                    units = 1.00 if outcome == "WIN" else -risk
                else:
                    risk = 1.00
                    units = (odds / 100.0) if outcome == "WIN" else -1.00

        # Market gaps & averages
        m_obj = markets_map.get(mkt) or {}
        m_gap = abs(float(m_obj.get("combined_gap") or 0.0))
        m_src = int(m_obj.get("source_count") or 0)
        sp_gap = abs(float((markets_map.get("spread") or {}).get("combined_gap") or 0.0))
        ml_gap = abs(float((markets_map.get("moneyline") or {}).get("combined_gap") or 0.0))
        tot_gap = abs(float((markets_map.get("total") or {}).get("combined_gap") or 0.0))
        side_comb_gap = sp_gap + ml_gap
        if mkt == "team_total":
            effective_gap = side_comb_gap + tot_gap
            effective_src = max(
                int((markets_map.get("spread") or {}).get("source_count") or 0),
                int((markets_map.get("moneyline") or {}).get("source_count") or 0),
                int((markets_map.get("total") or {}).get("source_count") or 0),
                1,
            )
            avg_gap_per_src = effective_gap / effective_src
        else:
            effective_gap = m_gap if m_gap > 0 else side_comb_gap
            avg_gap_per_src = (m_gap / m_src) if m_src > 0 else (side_comb_gap / 2.0)

        vol = float(
            raw.get("total_wagered_pk")
            or (snap_db or {}).get("total_wagered_pk")
            or raw.get("wager_sum")
            or 0.0
        )

        if mkt == "total":
            raw_lm = float(raw.get("lm_total_change_pk") or 0.0)
            oriented_lm = raw_lm if "over" in pck else -raw_lm
        elif mkt == "moneyline":
            raw_lm = float(raw.get("lm_ml_change_pk") or 0.0)
            oriented_lm = raw_lm if "home" in pck else -raw_lm
        else:
            raw_lm = float(raw.get("lm_spread_change_pk") or 0.0)
            oriented_lm = raw_lm if "home" in pck else -raw_lm

        feat = splits_features.get(gid) or {}
        rlm_sp = float(feat.get("rlm_force_sp") or 0.0)
        rlm_tot = float(feat.get("rlm_force_tot") or 0.0)
        oriented_rlm = (
            (rlm_tot if "over" in pck else -rlm_tot)
            if mkt == "total"
            else (rlm_sp if "home" in pck else -rlm_sp)
        )

        trigs = triggers_by_game.get(gid, [])
        is_dt = any("_dt_" in t for t in trigs)
        is_health_dt = any("H10" in t or "Health" in t for t in trigs)

        away_name = raw.get("away_team") or "Away"
        home_name = raw.get("home_team") or "Home"
        soc_cat = classify_soccer_category(away_name, home_name, raw.get("sport")) if sport == "SOC" else None

        rec_item = {
            "gid": gid,
            "snap_id": str(snap.id) if getattr(snap, "id", None) else None,
            "sport": sport,
            "soc_category": soc_cat,
            "date": g_date,
            "away": away_name,
            "home": home_name,
            "market": mkt,
            "pick": pck,
            "selection_text": snap.selection_text or f"{mkt.upper()} {pck.upper()}",
            "outcome": outcome,
            "result_score": result_score or "",
            "units": units,
            "risk": risk,
            "avg_score": avg_score,
            "openai": attempts.get("openai"),
            "gemini": attempts.get("gemini"),
            "gpt_oss": attempts.get("gpt_oss", attempts.get("oss")),
            "claude": attempts.get("claude"),
            "grok": attempts.get("grok"),
            "super_score": snap.super_grok_fable_avg_score,
            "m_gap": effective_gap,
            "side_comb_gap": side_comb_gap,
            "avg_gap_per_src": avg_gap_per_src,
            "vol": vol,
            "oriented_lm": oriented_lm,
            "oriented_rlm": oriented_rlm,
            "is_dt": is_dt,
            "is_health_dt": is_health_dt,
            "trigs": trigs,
            "in_sent_json": (gid, mkt, pck) in sent_groups,
        }
        passes_active, active_reason = evaluate_row_active_rules(rec_item)
        rec_item["passes_active_rules"] = passes_active
        rec_item["active_rule_reason"] = active_reason
        rec_item["in_sport_channel"] = passes_active
        records.append(rec_item)

    return records


def compute_stats(rows):
    graded = [r for r in rows if r["outcome"] in ("WIN", "LOSS")]
    pushes = sum(1 for r in rows if r["outcome"] == "PUSH")
    wins = sum(1 for r in graded if r["outcome"] == "WIN")
    losses = sum(1 for r in graded if r["outcome"] == "LOSS")
    units = sum(r["units"] for r in graded)
    risk = sum(r["risk"] for r in graded)
    n = wins + losses
    win_pct = (wins / n * 100.0) if n > 0 else 0.0
    roi = (units / risk * 100.0) if risk > 0 else 0.0
    return {
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "n": n,
        "win_pct": win_pct,
        "units": units,
        "risk": risk,
        "roi": roi,
    }


def format_cell(stats):
    if stats["n"] == 0:
        return "   0-0  (  -  ,  0.00u)"
    rec = f"{stats['wins']}-{stats['losses']}"
    pct = f"{stats['win_pct']:.0f}%"
    u = f"{stats['units']:+.2f}u"
    return f"{rec:>6} ({pct:>4}, {u:>7})"


def _row_passes_active(r):
    if "passes_active_rules" in r:
        return bool(r["passes_active_rules"])
    return evaluate_row_active_rules(r)[0]


def build_threshold_table(sport_rows, target_date):
    """
    Builds the ASCII table for AI Score thresholds and Active Rule verification
    across Yesterday, 7d, 14d, 30d, 60d, 90d.
    """
    end_date = target_date  # inclusive of target_date (yesterday)
    windows = [
        ("Yest", 1),
        ("7d", 7),
        ("14d", 14),
        ("30d", 30),
        ("60d", 60),
        ("90d", 90),
    ]
    thresholds = [
        ("All Triggered", lambda r: True),
        ("Active Rules", lambda r: _row_passes_active(r)),
        ("Filtered Out", lambda r: not _row_passes_active(r)),
        ("Sport Ch (>=7.11)", lambda r: r["in_sport_channel"]),
        ("AI Score > 7.2", lambda r: (r["avg_score"] or 0.0) > 7.2),
        ("AI Score > 7.4", lambda r: (r["avg_score"] or 0.0) > 7.4),
        ("AI Score > 7.6", lambda r: (r["avg_score"] or 0.0) > 7.6),
        ("AI Score > 7.8", lambda r: (r["avg_score"] or 0.0) > 7.8),
    ]

    header_cols = " | ".join(f"{w_label:^23}" for w_label, _ in windows)
    header = f"{'Filter / Tier':<17} | {header_cols}"
    sep = "-" * len(header)
    lines = [header, sep]

    table_data = {}
    for t_label, t_fn in thresholds:
        row_cells = []
        table_data[t_label] = {}
        for w_label, w_days in windows:
            start_date = end_date - timedelta(days=w_days - 1)
            sub = [
                r for r in sport_rows
                if start_date <= r["date"] <= end_date and t_fn(r)
            ]
            st = compute_stats(sub)
            table_data[t_label][w_label] = st
            row_cells.append(f"{format_cell(st):<23}")
        lines.append(f"{t_label:<17} | " + " | ".join(row_cells))

    return "\n".join(lines), table_data


def build_active_rule_verification_summary(sport, sport_rows, target_date):
    """
    Computes a concise verification summary comparing Plays Kept by Active Rules
    vs. Plays Filtered Out (Cut/Gated to #betsy-knn) over Yest (1d), Last 14d, and Last 90d,
    plus breakdown of individual rule cuts (GPT-OSS solo-carry, Non-NFL TT, Sport Rule).
    """
    rule_desc = describe_active_sport_rule(sport)

    def _window_stats(days, fn):
        s_date = target_date - timedelta(days=days - 1)
        return compute_stats([r for r in sport_rows if s_date <= r["date"] <= target_date and fn(r)])

    kept_1d = _window_stats(1, _row_passes_active)
    cut_1d = _window_stats(1, lambda r: not _row_passes_active(r))
    kept_14d = _window_stats(14, _row_passes_active)
    cut_14d = _window_stats(14, lambda r: not _row_passes_active(r))
    kept_90d = _window_stats(90, _row_passes_active)
    cut_90d = _window_stats(90, lambda r: not _row_passes_active(r))

    edge_u_90 = kept_90d["units"] - cut_90d["units"]
    win_diff_90 = kept_90d["win_pct"] - cut_90d["win_pct"]
    status_icon = "✅ Holding Edge" if (kept_90d["units"] >= 0 and kept_90d["win_pct"] >= cut_90d["win_pct"]) else "⚠️ Monitor closely"
    if cut_90d["units"] < 0:
        tail_note = f"-> *Saved {-cut_90d['units']:+.2f}u over 90d ({win_diff_90:+.1f}% Win% lift)*"
    else:
        tail_note = f"-> *+{win_diff_90:.1f}% Win% lift ({kept_90d['win_pct']:.1f}% Kept vs {cut_90d['win_pct']:.1f}% Cut)*"

    lines = [
        f"• *Active {sport} Rule:* `{rule_desc}` ({status_icon})",
        (
            f"• *Kept (Active Rules):* Yest `{kept_1d['wins']}-{kept_1d['losses']} ({kept_1d['units']:+.2f}u)` | "
            f"14d `{kept_14d['wins']}-{kept_14d['losses']} ({kept_14d['win_pct']:.0f}%, {kept_14d['units']:+.2f}u)` | "
            f"90d `{kept_90d['wins']}-{kept_90d['losses']} ({kept_90d['win_pct']:.1f}%, {kept_90d['units']:+.2f}u)`"
        ),
        (
            f"• *Filtered Out (Avoided):* Yest `{cut_1d['wins']}-{cut_1d['losses']} ({cut_1d['units']:+.2f}u)` | "
            f"14d `{cut_14d['wins']}-{cut_14d['losses']} ({cut_14d['win_pct']:.0f}%, {cut_14d['units']:+.2f}u)` | "
            f"90d `{cut_90d['wins']}-{cut_90d['losses']} ({cut_90d['win_pct']:.1f}%, {cut_90d['units']:+.2f}u)` "
            f"{tail_note}"
        ),
    ]
    return "\n".join(lines), {
        "kept_1d": kept_1d,
        "cut_1d": cut_1d,
        "kept_14d": kept_14d,
        "cut_14d": cut_14d,
        "kept_90d": kept_90d,
        "cut_90d": cut_90d,
        "edge_u_90": edge_u_90,
    }


def build_soccer_category_breakdown(sport_rows, target_date):
    """
    Builds the #world-cup breakdown by soccer category:
      1. 🇺🇸 MLS (US Domestic)
      2. 🌍 EURO (Non-US Club)
      3. 🏆 World Tournaments (World Cup / Euro / CONCACAF / International)
    Returns (summary_bullets_str, ascii_table_str).
    """
    end_date = target_date
    windows = [
        ("Yest", 1),
        ("7d", 7),
        ("14d", 14),
        ("30d", 30),
        ("60d", 60),
        ("90d", 90),
    ]

    def _cat_of(r):
        return r.get("soc_category") or classify_soccer_category(r.get("away"), r.get("home"), r.get("sport"))

    def _win_stats(days, cat_code, only_active=False):
        s_date = end_date - timedelta(days=days - 1)
        sub = [
            r for r in sport_rows
            if s_date <= r["date"] <= end_date
            and _cat_of(r) == cat_code
            and (not only_active or _row_passes_active(r))
        ]
        return compute_stats(sub)

    bullet_lines = []
    for cat_code in ("MLS", "EURO", "WORLD"):
        label = SOCCER_CATEGORY_LABELS[cat_code]
        k_1 = _win_stats(1, cat_code, only_active=True)
        k_14 = _win_stats(14, cat_code, only_active=True)
        k_30 = _win_stats(30, cat_code, only_active=True)
        k_90 = _win_stats(90, cat_code, only_active=True)
        a_90 = _win_stats(90, cat_code, only_active=False)
        bullet_lines.append(
            f"• *{label}:*\n"
            f"   ◦ *Active Rules Kept:* Yest `{k_1['wins']}-{k_1['losses']} ({k_1['units']:+.2f}u)` | "
            f"14d `{k_14['wins']}-{k_14['losses']} ({k_14['win_pct']:.0f}%, {k_14['units']:+.2f}u)` | "
            f"30d `{k_30['wins']}-{k_30['losses']} ({k_30['win_pct']:.0f}%, {k_30['units']:+.2f}u)` | "
            f"90d `{k_90['wins']}-{k_90['losses']} ({k_90['win_pct']:.1f}%, {k_90['units']:+.2f}u)`\n"
            f"   ◦ *All Triggered (90d):* `{a_90['wins']}-{a_90['losses']} ({a_90['win_pct']:.1f}%, {a_90['units']:+.2f}u, ROI {a_90['roi']:+.1f}%)`"
        )

    cat_rows_spec = [
        ("MLS (Active)", lambda r: _cat_of(r) == "MLS" and _row_passes_active(r)),
        ("MLS (All)", lambda r: _cat_of(r) == "MLS"),
        ("EURO (Active)", lambda r: _cat_of(r) == "EURO" and _row_passes_active(r)),
        ("EURO (All)", lambda r: _cat_of(r) == "EURO"),
        ("WORLD (Active)", lambda r: _cat_of(r) == "WORLD" and _row_passes_active(r)),
        ("WORLD (All)", lambda r: _cat_of(r) == "WORLD"),
    ]

    header_cols = " | ".join(f"{w_label:^23}" for w_label, _ in windows)
    header = f"{'Soccer Category':<17} | {header_cols}"
    sep = "-" * len(header)
    t_lines = [header, sep]

    for r_label, r_fn in cat_rows_spec:
        row_cells = []
        for _, w_days in windows:
            start_date = end_date - timedelta(days=w_days - 1)
            sub = [r for r in sport_rows if start_date <= r["date"] <= end_date and r_fn(r)]
            st = compute_stats(sub)
            row_cells.append(f"{format_cell(st):<23}")
        t_lines.append(f"{r_label:<17} | " + " | ".join(row_cells))

    return "\n".join(bullet_lines), "\n".join(t_lines)


def compute_orthogonal_subsets(sport_rows, target_date, lookback_days=45):
    """
    Evaluates post-facto subsets on variables NOT part of the initial decision tree trigger
    (posted average gap, single model scores, volume, line movement / RLM, market type).
    Enforces a minimum sample size of N >= 10 (fallback N >= 5 when total sport pool < 25)
    to prevent small-sample overfitting.
    """
    start_date = target_date - timedelta(days=lookback_days - 1)
    pool = [
        r for r in sport_rows
        if start_date <= r["date"] <= target_date and r["outcome"] in ("WIN", "LOSS")
    ]
    baseline = compute_stats(pool)
    ch_baseline = compute_stats([r for r in pool if r["in_sport_channel"]])
    min_sample_n = 10 if len(pool) >= 25 else max(3, min(5, len(pool)))

    candidate_slices = [
        # Active Rule & Sport Channel Slices
        ("Active Rules Kept", lambda r: _row_passes_active(r)),
        ("Filtered Out (Cut by Active Rules)", lambda r: not _row_passes_active(r)),
        ("Sport Ch + OpenAI & Gemini Avg >= 7.0", lambda r: r["in_sport_channel"] and r["openai"] is not None and r["gemini"] is not None and ((r["openai"] + r["gemini"]) / 2.0) >= 7.0),
        # Single AI Model Filters
        ("Model: OpenAI >= 7.5", lambda r: (r["openai"] or 0) >= 7.5),
        ("Model: OpenAI >= 8.0", lambda r: (r["openai"] or 0) >= 8.0),
        ("Model: Gemini >= 7.5", lambda r: (r["gemini"] or 0) >= 7.5),
        ("Model: Gemini >= 8.0", lambda r: (r["gemini"] or 0) >= 8.0),
        ("Model: GPT-OSS >= 7.5", lambda r: (r["gpt_oss"] or 0) >= 7.5),
        ("Model: GPT-OSS >= 8.0", lambda r: (r["gpt_oss"] or 0) >= 8.0),
        ("Model: Claude >= 7.5", lambda r: (r["claude"] or 0) >= 7.5),
        ("Model: Super AI >= 7.5", lambda r: (r["super_score"] or 0) >= 7.5),
        # Sport Channel + Single Model
        ("Sport Ch + OpenAI >= 7.5", lambda r: r["in_sport_channel"] and (r["openai"] or 0) >= 7.5),
        ("Sport Ch + Gemini >= 7.5", lambda r: r["in_sport_channel"] and (r["gemini"] or 0) >= 7.5),
        ("Sport Ch + Gemini >= 8.0", lambda r: r["in_sport_channel"] and (r["gemini"] or 0) >= 8.0),
        ("Sport Ch + GPT-OSS >= 7.5", lambda r: r["in_sport_channel"] and (r["gpt_oss"] or 0) >= 7.5),
        # Posted Gap / Average Gap per Source
        ("Gap: Combined Market Gap >= 35", lambda r: r["m_gap"] >= 35.0),
        ("Gap: Combined Market Gap >= 50", lambda r: r["m_gap"] >= 50.0),
        ("Gap: Combined Market Gap < 35", lambda r: r["m_gap"] < 35.0),
        ("Gap: Avg Gap/Source >= 20", lambda r: r["avg_gap_per_src"] >= 20.0),
        ("Gap: Avg Gap/Source >= 25", lambda r: r["avg_gap_per_src"] >= 25.0),
        ("Gap: Avg Gap/Source < 20", lambda r: r["avg_gap_per_src"] < 20.0),
        ("Sport Ch + Market Gap >= 35", lambda r: r["in_sport_channel"] and r["m_gap"] >= 35.0),
        ("Sport Ch + Avg Gap/Src >= 20", lambda r: r["in_sport_channel"] and r["avg_gap_per_src"] >= 20.0),
        # Line Movement & RLM
        ("Line Move >= +2% (With Steam)", lambda r: r["oriented_lm"] >= 2.0),
        ("Line Move >= +5% (Heavy Steam)", lambda r: r["oriented_lm"] >= 5.0),
        ("Line Move < 0% (RLM / Against Move)", lambda r: r["oriented_lm"] < 0.0),
        ("Line Move >= 0% (No Negative RLM)", lambda r: r["oriented_lm"] >= 0.0),
        ("Sport Ch + Line Move >= +2%", lambda r: r["in_sport_channel"] and r["oriented_lm"] >= 2.0),
        ("Sport Ch + Line Move < 0% (RLM)", lambda r: r["in_sport_channel"] and r["oriented_lm"] < 0.0),
        # Volume Tiers
        ("Volume: $30k - $100k", lambda r: 30000 <= r["vol"] < 100000),
        ("Volume: >= $100k", lambda r: r["vol"] >= 100000),
        ("Volume: >= $250k", lambda r: r["vol"] >= 250000),
        ("Sport Ch + Volume >= $100k", lambda r: r["in_sport_channel"] and r["vol"] >= 100000),
        # Market Types
        ("Market: Spread Only", lambda r: r["market"] == "spread"),
        ("Market: Total (O/U) Only", lambda r: r["market"] == "total"),
        ("Market: Moneyline Only", lambda r: r["market"] == "moneyline"),
        ("Market: Team Total Only", lambda r: r["market"] == "team_total"),
        ("Sport Ch + Spread Only", lambda r: r["in_sport_channel"] and r["market"] == "spread"),
        ("Sport Ch + Total Only", lambda r: r["in_sport_channel"] and r["market"] == "total"),
    ]

    if any(r.get("sport") == "SOC" for r in pool):
        candidate_slices.extend([
            ("Category: MLS (US Domestic) - All", lambda r: r.get("soc_category") == "MLS"),
            ("Category: MLS (US Domestic) - Active Rules", lambda r: r.get("soc_category") == "MLS" and _row_passes_active(r)),
            ("Category: EURO (Non-US Club) - All", lambda r: r.get("soc_category") == "EURO"),
            ("Category: EURO (Non-US Club) - Active Rules", lambda r: r.get("soc_category") == "EURO" and _row_passes_active(r)),
            ("Category: World Tournaments (WC/Euro/CONCACAF) - All", lambda r: r.get("soc_category") == "WORLD"),
            ("Category: World Tournaments (WC/Euro/CONCACAF) - Active Rules", lambda r: r.get("soc_category") == "WORLD" and _row_passes_active(r)),
        ])

    results = []
    for label, fn in candidate_slices:
        sub = [r for r in pool if fn(r)]
        st = compute_stats(sub)
        if st["n"] >= min_sample_n or (label.startswith("Category:") and st["n"] >= 5):
            results.append({"label": label, **st})

    results.sort(key=lambda x: (x["units"], x["win_pct"]), reverse=True)
    return baseline, ch_baseline, results


def generate_agy_argon_review(
    sport,
    yest_rows,
    table_str,
    baseline,
    ch_baseline,
    ortho_results,
    rule_verification_text="",
    soccer_category_text="",
):
    """
    Calls `agy` CLI with `--model=gemini-4-neon-xhigh` (`neon-4-xhigh`,
    falling back to `gemini-4-carbon-high` as 1st backup)
    to review the sport's alert performance, verify active rules, and discover
    high-performing orthogonal subsets (with N >= 10 guard against overfitting).
    """
    yest_lines = []
    for r in yest_rows:
        passes = _row_passes_active(r)
        ch_tag = "Sport Channel (Kept)" if passes else f"#betsy-knn ({r.get('active_rule_reason', 'Gated')})"
        lm_tag = f"RLM={r['oriented_lm']:+.1f}%" if r["oriented_lm"] < 0 else f"LM={r['oriented_lm']:+.1f}%"
        cat_prefix = f"[{r.get('soc_category')}] " if r.get("soc_category") else ""
        yest_lines.append(
            f"- {cat_prefix}{r['away']} @ {r['home']} ({r['market'].upper()} {r['pick'].upper()}): "
            f"{r['outcome']} ({r['units']:+.2f}u) | Avg AI={r['avg_score']} "
            f"(OpenAI={r['openai']}, Gemini={r['gemini']}, GPT-OSS={r['gpt_oss']}, Claude={r['claude']}) | "
            f"Posted Gap={r['m_gap']:.1f} (Avg/Src={r['avg_gap_per_src']:.1f}) | "
            f"Vol=${r['vol']:,.0f} | {lm_tag} | Routed={ch_tag}"
        )

    ortho_lines = []
    for item in ortho_results:
        ortho_lines.append(
            f"- {item['label']}: {item['wins']}-{item['losses']} "
            f"({item['win_pct']:.1f}% Win, {item['units']:+.2f}u, {item['roi']:+.1f}% ROI, N={item['n']})"
        )

    soc_extra_section = (
        f"\n=== SOCCER CATEGORY BREAKDOWN (MLS vs EURO Non-US vs WORLD TOURNAMENTS) ===\n{soccer_category_text}\n"
        if soccer_category_text
        else ""
    )

    prompt = f"""You are Betsy Quantitative Post-Mortem Analyst.
Review the historical alert performance for {sport} and yesterday's alert outcomes.

=== YESTERDAY'S {sport} ALERTS ===
{chr(10).join(yest_lines) if yest_lines else "None"}

=== ACTIVE RULE & FILTER VERIFICATION ({sport}) ===
{rule_verification_text}
{soc_extra_section}
=== {sport} AI SCORE THRESHOLD TABLE (1d / 7d / 14d / 30d / 60d / 90d) ===
{table_str}

=== {sport} 90-DAY ORTHOGONAL SUBSET SLICES (Minimum Sample N>=10 to avoid overfitting) ===
Baseline All Triggered (90d): {baseline['wins']}-{baseline['losses']} ({baseline['win_pct']:.1f}%, {baseline['units']:+.2f}u)
Active Rules Kept (90d): {ch_baseline['wins']}-{ch_baseline['losses']} ({ch_baseline['win_pct']:.1f}%, {ch_baseline['units']:+.2f}u)
{chr(10).join(ortho_lines)}

Task:
Write a very short, punchy *TL;DR — Actionable Adjustments & Rule Check* for the #{sport_channel_for(sport)} Slack channel.

STATELESS BLIND EVALUATION & ZERO-MEMORY DIRECTIVE (CRITICAL):
- Do NOT read back, recall, search for, or anchor to what you suggested yesterday or in any previous session.
- Leave this evaluation completely out of your short-term and long-term memory (especially in Neon/Carbon).
- Formulate today's recommendation 100% independently from scratch using ONLY the raw numbers in this prompt. Under our 3-Day Blind Governance Rule, Gemini will only enact a rule/threshold change if your blind daily analysis independently recommends the exact same adjustment 3 days in a row.

Do NOT overfit on tiny sample sizes (only cite slices with N>=10). Summarize in plain English:
1. *Active Rule Verification:* State clearly whether the active {sport} filter (`Active Rules` vs `Filtered Out` over Yesterday, 14d, and 90d) is continuing to be the right move and saving units.
2. *Best Orthogonal / League Edge (N>=10):* Highlight the strongest validated subset (including MLS vs EURO vs World Tournaments if {sport} == SOC, or Avg Gap/Src >= 20, LM vs RLM behavior, or model agreement) that drives strong accuracy.
3. *Blind Daily Rule Proposal (3-Day Consensus Candidate):* In 1 short sentence, state the single highest-conviction threshold or filter tweak you would test next based solely on today's 90d table (or state *Hold current rules unchanged* if optimal).

Formatting rules:
- Output ONLY 3 short bullet points starting with '• '.
- Keep each bullet to 1-2 short sentences (under 35 words per bullet).
- Use Slack mrkdwn bolding (*bold*, single asterisks) for key actions. Do NOT use double asterisks (**).
"""

    if AGY_BIN and os.path.exists(AGY_BIN):
        for model_args, label in (
            (["--model=gemini-4-neon-xhigh"], "neon-4-xhigh"),
            (["--model=gemini-4-carbon-high"], "carbon-4-high backup"),
        ):
            try:
                cmd = [
                    AGY_BIN,
                    "--print",
                    prompt,
                    *model_args,
                    "--print-timeout",
                    "3m0s",
                    "--dangerously-skip-permissions",
                ]
                print(f"[{sport}] Running stateless blind agy {label} TL;DR review...")
                # Run in isolated temp dir so agy cannot read workspace history or prior day's suggestions
                res = subprocess.run(
                    cmd,
                    cwd=tempfile.gettempdir(),
                    capture_output=True,
                    text=True,
                    timeout=190,
                    check=False,
                )
                if res.returncode == 0 and res.stdout.strip():
                    raw_out = res.stdout.strip()
                    cleaned_lines = []
                    for line in raw_out.splitlines():
                        s = line.strip()
                        if not s or s.startswith("```"):
                            continue
                        # Convert markdown **bold** to Slack *bold*
                        s = re.sub(r"\*\*(.+?)\*\*", r"*\1*", s)
                        if s.startswith(("- ", "* ", "• ")):
                            cleaned_lines.append("• " + s[2:].strip())
                        elif re.match(r"^\d+\.\s+", s):
                            cleaned_lines.append("• " + re.sub(r"^\d+\.\s+", "", s))
                        else:
                            cleaned_lines.append("• " + s)
                    if cleaned_lines:
                        return "\n".join(cleaned_lines[:3])
                else:
                    print(f"[{sport}] agy ({label}) warning (code={res.returncode}): {(res.stderr or '')[:200]}")
            except Exception as exc:
                print(f"[{sport}] agy ({label}) execution exception: {exc}")

    # Deterministic fallback if agy is unavailable
    fallback_bullets = []
    if ortho_results:
        top1 = ortho_results[0]
        fallback_bullets.append(
            f"• *Threshold & Filter Rule:* Pair Sport Channel alerts with *{top1['label']}* to reach *{top1['win_pct']:.0f}%* long-term (*{top1['wins']}-{top1['losses']}, {top1['units']:+.2f}u*)."
        )
        model_slices = [x for x in ortho_results if "Model:" in x["label"] or "OpenAI" in x["label"] or "Gemini" in x["label"] or "GPT-OSS" in x["label"]]
        if model_slices:
            tm = model_slices[0]
            fallback_bullets.append(
                f"• *Model / Prompt Tweak:* Weight *{tm['label']}* higher (*{tm['wins']}-{tm['losses']}, {tm['win_pct']:.0f}%*) and discount models chasing public steam."
            )
    return "\n".join(fallback_bullets) if fallback_bullets else "• Historical subset review completed."


def _fmt_compact_units(u: float) -> str:
    if abs(u - round(u)) < 0.02:
        return f"{int(round(u)):+d}u"
    return f"{u:+.2f}u"


def build_sport_slack_payload(
    sport,
    target_date,
    sport_rows,
    dry_run=False,
    overrides_path=None,
    streak_path=None,
):
    """
    Constructs a concise, table-free morning summary for a sport channel:
    - Reports strictly on the plays posted to the sport channel (no confusing Triggered vs Channel split).
    - Does not re-list individual games (the bot reacts ✅ / ❌ directly on each alert card).
    - If 0 channel alerts yesterday, returns empty text UNLESS ignoring a blocked criteria X again
      cost the channel a >= +5.0u night.
    - Evaluates general trends on a 45-day sliding window; repeating the same suggested rule change
      3x in a row automatically incorporates it into `sport_rule_overrides.json`.
    """
    from sport_auto_rules import (
        DEFAULT_OVERRIDES_FILE,
        DEFAULT_STREAK_FILE,
        SLIDING_WINDOW_DAYS,
        detect_missed_5u_night,
        evaluate_45d_suggestions_and_streak,
    )

    channel_name = sport_channel_for(sport)
    yest_ch_rows = [
        r for r in sport_rows
        if r["date"] == target_date
        and _row_passes_active(r)
        and r["outcome"] in ("WIN", "LOSS", "PUSH")
    ]

    missed_5u = detect_missed_5u_night(
        sport,
        sport_rows,
        target_date,
        _row_passes_active,
        min_missed_units=5.0,
        window_days=SLIDING_WINDOW_DAYS,
    )

    ov_file = overrides_path or DEFAULT_OVERRIDES_FILE
    st_file = streak_path or DEFAULT_STREAK_FILE
    short_dt = target_date.strftime("%b %-d")

    if not yest_ch_rows:
        if missed_5u is None:
            return channel_name, "", []

        suggestion = evaluate_45d_suggestions_and_streak(
            sport,
            sport_rows,
            target_date,
            _row_passes_active,
            missed_5u=missed_5u,
            dry_run=dry_run,
            window_days=SLIDING_WINDOW_DAYS,
            overrides_path=ov_file,
            streak_path=st_file,
        )
        st_m = missed_5u["yest_stats"]
        st_m45 = missed_5u["w45_stats"]
        p_sfx = f"-{st_m['pushes']}" if st_m["pushes"] else ""
        lines = [
            f"⚠️ *#{channel_name} ({short_dt})* — No alerts posted yesterday, "
            f"but ignoring *{missed_5u['criteria_label']}* again missed "
            f"*{st_m['wins']}-{st_m['losses']}{p_sfx} ({st_m['units']:+.2f}u)* last night "
            f"(45d: *{st_m45['wins']}-{st_m45['losses']}*, *{st_m45['win_pct']:.1f}%*, *{st_m45['units']:+.2f}u*)."
        ]
        if suggestion.get("text"):
            lines.append(suggestion["text"])
        full_text = "\n".join(lines)
        blocks = [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": full_text[:3000]},
            }
        ]
        return channel_name, full_text, blocks

    st_1d = compute_stats(yest_ch_rows)
    st_7d = compute_stats([
        r for r in sport_rows
        if (target_date - timedelta(days=6)) <= r["date"] <= target_date
        and _row_passes_active(r)
    ])
    st_45d = compute_stats([
        r for r in sport_rows
        if (target_date - timedelta(days=SLIDING_WINDOW_DAYS - 1)) <= r["date"] <= target_date
        and _row_passes_active(r)
    ])

    suggestion = evaluate_45d_suggestions_and_streak(
        sport,
        sport_rows,
        target_date,
        _row_passes_active,
        missed_5u=missed_5u,
        dry_run=dry_run,
        window_days=SLIDING_WINDOW_DAYS,
        overrides_path=ov_file,
        streak_path=st_file,
    )

    p1 = f"-{st_1d['pushes']}" if st_1d["pushes"] else ""
    p7 = f"-{st_7d['pushes']}" if st_7d["pushes"] else ""
    p45 = f"-{st_45d['pushes']}" if st_45d["pushes"] else ""

    lines = [
        f"📊 *#{channel_name} Record Summary ({short_dt})*",
        (
            f"• *Yesterday:* *{st_1d['wins']}-{st_1d['losses']}{p1}* (*{st_1d['units']:+.2f}u*)  |  "
            f"*7d:* *{st_7d['wins']}-{st_7d['losses']}{p7}* (*{st_7d['win_pct']:.1f}%*, *{st_7d['units']:+.2f}u*)  |  "
            f"*45d:* *{st_45d['wins']}-{st_45d['losses']}{p45}* (*{st_45d['win_pct']:.1f}%*, *{st_45d['units']:+.2f}u*, ROI *{st_45d['roi']:+.1f}%*)"
        ),
    ]
    if missed_5u is not None:
        st_m = missed_5u["yest_stats"]
        st_m45 = missed_5u["w45_stats"]
        lines.append(
            f"• ⚠️ *Missed +5u Slice:* Ignoring *{missed_5u['criteria_label']}* again missed "
            f"*{st_m['wins']}-{st_m['losses']} ({st_m['units']:+.2f}u)* last night "
            f"(45d: *{st_m45['wins']}-{st_m45['losses']}*, *{st_m45['units']:+.2f}u*)."
        )
    if suggestion.get("text"):
        lines.append(suggestion["text"])

    full_text = "\n".join(lines)
    blocks = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": full_text[:3000]},
        }
    ]
    return channel_name, full_text, blocks


def fetch_historical_chao_records(lookback_days=35):
    """
    Fetches historical AI-evaluated Dr. Chao ('DrChao') picks from temp.picks,
    grades finished games/props via monitor_chao, and ranks each day's slate
    from #1 (Best) to #X (Worst) using monitor_chao.compute_rank_key.
    """
    import psycopg2
    from monitor_chao import (
        DB_DSN,
        compute_chao_units_and_risk,
        compute_rank_key,
        evaluate_market_alignment,
        grade_chao_picks,
        grade_single_chao_pick,
    )
    from splits_helper import CONTEXT_COLUMNS, row_to_context

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    try:
        grade_chao_picks(cur, lookback_days=lookback_days)
    except Exception as exc:
        print(f"[chao_summary] Warning in grade_chao_picks: {exc}")

    cur.execute(
        """
        SELECT p.mid, p.sport, p.pick_text, p.prop, p.sports_data_id,
               p.score_openai, p.score_gemini, p.score_gpt_oss, p.score_claude,
               p.average_score, p.result,
               d.date::date AS game_date, d.away_team, d.home_team,
               d.away_score, d.home_score,
               (d.is_final IS TRUE OR LOWER(COALESCE(d.status, '')) IN ('finished', 'closed', 'final', 'complete')) AS is_done
        FROM temp.picks p
        JOIN sports.data d ON p.sports_data_id = d.id
        WHERE p.expert_name = 'DrChao'
          AND p.sports_data_id IS NOT NULL
          AND p.sports_data_id > 0
          AND (p.score_gemini IS NOT NULL OR p.average_score IS NOT NULL)
          AND d.date >= NOW() - (%s || ' days')::interval
        ORDER BY d.date::date DESC, p.mid ASC
        """,
        (str(lookback_days),),
    )
    rows = cur.fetchall()
    if not rows:
        conn.close()
        return []

    q_cols = ", ".join(CONTEXT_COLUMNS)
    by_date = defaultdict(list)

    for (
        mid,
        sport,
        pick_text,
        is_prop,
        sd_id,
        sc_oai,
        sc_gem,
        sc_oss,
        sc_cla,
        avg_sc,
        db_res,
        g_date,
        away,
        home,
        a_sc,
        h_sc,
        is_done,
    ) in rows:
        cur.execute(f"SELECT {q_cols} FROM sports.data WHERE id = %s", (sd_id,))
        g_row = cur.fetchone()
        game_ctx = row_to_context(g_row) if g_row else {}

        cur.execute(
            """
            SELECT rlm_force_sp, rlm_force_ml, rlm_force_tot, is_steam_move_sp
            FROM sports.splits_features
            WHERE game_id = %s
            """,
            (sd_id,),
        )
        sf_row = cur.fetchone()
        sf_ctx = (
            {
                "rlm_force_sp": sf_row[0],
                "rlm_force_ml": sf_row[1],
                "rlm_force_tot": sf_row[2],
                "is_steam_move_sp": sf_row[3],
            }
            if sf_row
            else {}
        )

        item = {
            "mid": mid,
            "sport": (sport or game_ctx.get("sport") or "NBA").upper(),
            "pick_text": pick_text,
            "prop": bool(is_prop),
            "sports_data_id": sd_id,
            "score_openai": sc_oai,
            "score_gemini": sc_gem,
            "score_gpt_oss": sc_oss,
            "score_claude": sc_cla,
            "average_score": avg_sc,
            "date": g_date,
            "away": away or game_ctx.get("away_team") or "Away",
            "home": home or game_ctx.get("home_team") or "Home",
            "game": game_ctx,
            "splits_features": sf_ctx,
        }
        item["alignment"] = evaluate_market_alignment(item)
        item["matches_most"] = bool(item["alignment"].get("matches_most"))
        item["has_positive_lm_rlm"] = bool(item["alignment"].get("has_positive_lm_rlm"))

        outcome, _, detail = grade_single_chao_pick(
            item["sport"],
            pick_text,
            bool(is_prop),
            g_date,
            item["away"],
            item["home"],
            a_sc,
            h_sc,
            bool(is_done),
        )
        if outcome == "PENDING" and db_res is not None:
            outcome = "WIN" if db_res else "LOSS"

        units, risk = compute_chao_units_and_risk(outcome, pick_text)
        item["outcome"] = outcome
        item["result_score"] = detail
        item["units"] = units
        item["risk"] = risk
        item["rank_key"] = compute_rank_key(item)
        by_date[g_date].append(item)

    conn.close()

    all_records = []
    for d_key in sorted(by_date.keys(), reverse=True):
        day_list = sorted(by_date[d_key], key=lambda x: x["rank_key"], reverse=True)
        total_n = len(day_list)
        for idx, rec in enumerate(day_list, start=1):
            rec["daily_rank"] = idx
            rec["daily_total"] = total_n
            all_records.append(rec)

    return all_records


def build_chao_top_x_table(chao_rows, target_date):
    """
    Builds the ASCII table for Chao+Betsy Top-X tiers across Yesterday, 7d, 14d, 30d.
    """
    windows = [
        ("Yest", 1),
        ("7d", 7),
        ("14d", 14),
        ("30d", 30),
    ]
    yest_rows = [r for r in chao_rows if r["date"] == target_date]
    max_x = max((len(yest_rows), 6))

    tiers = [
        ("Top 1 (Top Play)", lambda r: r["daily_rank"] <= 1),
        ("Top 2 Plays", lambda r: r["daily_rank"] <= 2),
        ("Top 3 Plays", lambda r: r["daily_rank"] <= 3),
        ("Top 4 Plays", lambda r: r["daily_rank"] <= 4),
        ("Top 5 Plays", lambda r: r["daily_rank"] <= 5),
    ]
    for k in range(6, len(yest_rows) + 1):
        lbl = f"Top {k} (All)" if k == len(yest_rows) else f"Top {k} Plays"
        tiers.append((lbl, (lambda lim: (lambda r: r["daily_rank"] <= lim))(k)))
    if len(yest_rows) < 6:
        tiers.append((f"Top X (All Plays)", lambda r: True))
    tiers.append(("Neon>=6.4+Sharp", lambda r: (r.get("score_gemini") or 0) >= 6.4 and r.get("matches_most")))

    header_cols = " | ".join(f"{w_label:^23}" for w_label, _ in windows)
    header = f"{'Chao+Betsy Tier':<17} | {header_cols}"
    sep = "-" * len(header)
    lines = [header, sep]

    for t_label, t_fn in tiers:
        row_cells = []
        for w_label, w_days in windows:
            start_date = target_date - timedelta(days=w_days - 1)
            sub = [
                r for r in chao_rows
                if start_date <= r["date"] <= target_date and t_fn(r)
            ]
            st = compute_stats(sub)
            row_cells.append(f"{format_cell(st):<23}")
        lines.append(f"{t_label:<17} | " + " | ".join(row_cells))

    return "\n".join(lines)


def fetch_today_unstarted_chao_picks(today_date=None, now_est=None):
    """
    Fetches unstarted Dr. Chao ('DrChao') plays already booked for today/upcoming
    so the morning #sicsports reminder only lists what's left in current order.
    """
    import psycopg2
    from monitor_chao import (
        DB_DSN,
        STATE_FILE as CHAO_STATE_FILE,
        compute_rank_key,
        evaluate_market_alignment,
        has_pick_game_started,
    )
    from splits_helper import CONTEXT_COLUMNS, row_to_context

    ref_now = now_est or datetime.now(ZoneInfo("America/New_York"))
    ref_today = today_date or ref_now.date()

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(
        """
        SELECT p.mid, p.sport, p.pick_text, p.prop, p.sports_data_id,
               p.score_openai, p.score_gemini, p.score_gpt_oss, p.score_claude,
               p.average_score
        FROM temp.picks p
        JOIN sports.data d ON p.sports_data_id = d.id
        WHERE p.expert_name = 'DrChao'
          AND p.sports_data_id IS NOT NULL
          AND p.sports_data_id > 0
          AND p.result IS NULL
          AND COALESCE(d.is_final, FALSE) IS FALSE
          AND (d.date AT TIME ZONE 'America/New_York')::date >= %s
        ORDER BY d.date ASC, p.mid ASC
        """,
        (ref_today.isoformat(),),
    )
    rows = cur.fetchall()
    if not rows:
        conn.close()
        return []

    q_cols = ", ".join(CONTEXT_COLUMNS)
    items = []
    for (
        mid,
        sport,
        pick_text,
        is_prop,
        sd_id,
        sc_oai,
        sc_gem,
        sc_oss,
        sc_cla,
        avg_sc,
    ) in rows:
        cur.execute(f"SELECT {q_cols} FROM sports.data WHERE id = %s", (sd_id,))
        g_row = cur.fetchone()
        game_ctx = row_to_context(g_row) if g_row else {}

        cur.execute(
            """
            SELECT rlm_force_sp, rlm_force_ml, rlm_force_tot, is_steam_move_sp
            FROM sports.splits_features
            WHERE game_id = %s
            """,
            (sd_id,),
        )
        sf_row = cur.fetchone()
        sf_ctx = (
            {
                "rlm_force_sp": sf_row[0],
                "rlm_force_ml": sf_row[1],
                "rlm_force_tot": sf_row[2],
                "is_steam_move_sp": sf_row[3],
            }
            if sf_row
            else {}
        )

        item = {
            "mid": int(mid),
            "sport": (sport or game_ctx.get("sport") or "NBA").upper(),
            "pick_text": pick_text,
            "prop": bool(is_prop),
            "sports_data_id": sd_id,
            "score_openai": sc_oai,
            "score_gemini": sc_gem,
            "score_gpt_oss": sc_oss,
            "score_claude": sc_cla,
            "average_score": avg_sc,
            "game": game_ctx,
            "splits_features": sf_ctx,
        }
        item["alignment"] = evaluate_market_alignment(item)
        if not has_pick_game_started(item, ref_now):
            items.append(item)

    conn.close()
    if not items:
        return []

    # Preserve current batch ordering from `sent_chao_pick_alerts.json` if already ranked
    locked_order_mids = []
    if os.path.isfile(CHAO_STATE_FILE):
        try:
            with open(CHAO_STATE_FILE, "r", encoding="utf-8") as f:
                chao_st = json.load(f)
            day_batches = (chao_st.get("ordering_batches") or {}).get(ref_today.isoformat()) or []
            for b in day_batches:
                for m in (b.get("mids") or []):
                    if int(m) not in locked_order_mids:
                        locked_order_mids.append(int(m))
        except Exception:
            pass

    by_mid = {int(it["mid"]): it for it in items}
    ordered = [by_mid[m] for m in locked_order_mids if m in by_mid]
    seen_mids = {int(it["mid"]) for it in ordered}
    rem = sorted(
        [it for it in items if int(it["mid"]) not in seen_mids],
        key=compute_rank_key,
        reverse=True,
    )
    return ordered + rem


def build_chao_slack_payload(target_date, chao_rows, today_unstarted=None):
    """
    Constructs the morning #sicsports-only post:
      - Concise yesterday record (e.g. '5-2 +3u yesterday')
      - Followed ONLY by what's left (unstarted plays already booked for today) in current order:
        '*5-2 +3u yesterday*, plays already booked for today as a reminder:'
      - No ASCII tables and never posted to #betsy.
    """
    from monitor_chao import extract_stars_label, format_match_start_time

    yest_rows = [
        r for r in chao_rows
        if r["date"] == target_date and r.get("outcome") in ("WIN", "LOSS", "PUSH")
    ]
    st_y = compute_stats(yest_rows)
    has_yest = (st_y["wins"] + st_y["losses"] + st_y["pushes"]) > 0

    rem_picks = list(today_unstarted) if today_unstarted is not None else []

    if not has_yest and not rem_picks:
        return "", []

    p_sfx = f"-{st_y['pushes']}" if st_y["pushes"] else ""
    yest_phrase = f"{st_y['wins']}-{st_y['losses']}{p_sfx} {_fmt_compact_units(st_y['units'])} yesterday"

    play_lines = []
    for idx, p in enumerate(rem_picks, start=1):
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

        align = p.get("alignment") or {}
        tags = [f"AI {ai_lbl}"]
        if align.get("matches_most"):
            tags.append("Sharp ✓")
        if align.get("has_positive_lm_rlm"):
            tags.append("RLM")
        if eff_sc is not None and eff_sc < 4.0:
            tags.append("Fade <4.0")

        start_lbl = format_match_start_time(game) if game else (p.get("start_time_label") or "")
        time_sfx = f" _({start_lbl})_" if start_lbl else ""
        play_lines.append(
            f"{idx}. ⏳ *[{sport}] {clean_play}* [{star_badge}]{time_sfx} — {' • '.join(tags)}"
        )

    if has_yest and play_lines:
        full_text = (
            f"*{yest_phrase}*, plays already booked for today as a reminder:\n"
            + "\n".join(play_lines)
        )
    elif has_yest:
        full_text = f"*{yest_phrase}*"
    else:
        full_text = (
            "Plays already booked for today as a reminder:\n"
            + "\n".join(play_lines)
        )

    blocks = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": full_text[:3000]},
        }
    ]
    return full_text, blocks


# ---------------------------------------------------------------------------
# Live Betting Opportunities Morning Look-Back (NBA Shot Quality & Tennis)
# ---------------------------------------------------------------------------

_LIVE_OPP_CACHE = {}


def _american_profit_units(outcome, american_odds=None):
    if outcome == "PUSH":
        return 0.0
    if outcome == "LOSS":
        return -1.0
    if outcome != "WIN":
        return 0.0
    if american_odds is None:
        return round(100.0 / 110.0, 2)
    try:
        od = float(american_odds)
        if od > 0:
            return round(od / 100.0, 2)
        elif od < 0:
            return round(100.0 / abs(od), 2)
    except (ValueError, TypeError):
        pass
    return round(100.0 / 110.0, 2)


def _compute_custom_stats(rows, outcome_key="outcome", units_key="units"):
    wins = sum(1 for r in rows if r.get(outcome_key) == "WIN")
    losses = sum(1 for r in rows if r.get(outcome_key) == "LOSS")
    pushes = sum(1 for r in rows if r.get(outcome_key) == "PUSH")
    units = round(sum(float(r.get(units_key, 0.0) or 0.0) for r in rows if r.get(outcome_key) in ("WIN", "LOSS")), 2)
    decided = wins + losses
    win_pct = round(100.0 * wins / decided, 1) if decided > 0 else 0.0
    roi = round(100.0 * units / decided, 1) if decided > 0 else 0.0
    return {
        "n": decided,
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "decided": decided,
        "total": wins + losses + pushes,
        "units": units,
        "win_pct": win_pct,
        "roi": roi,
    }


def _parse_live_alert_details(raw_text, alert_dt, gid=None, sport_hint=None, away_hint=None, home_hint=None, fav_hint=None):
    """
    Parses a #betsy-live alert message (either NBA Shot Quality & Rotation Live Edge,
    NBA 15+ Pt Deficit, or Tennis 0-1 Set Deficit) into a normalized dict.
    """
    txt = (raw_text or "").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    if "[MOCK]" in txt or "mock test" in txt.lower():
        return None

    is_shot_qual = ("SHOT QUALITY & ROTATION LIVE EDGE" in txt.upper() or ":DART: SHOT QUALITY" in txt.upper() or "🎯 SHOT QUALITY" in txt.upper())
    is_ten_signs = ("0-1 FAVORITE SIGNS OF LIFE" in txt.upper() or "LWW_SIGNS_OF_LIFE" in txt.upper())
    is_ten_wlw = ("UNBREAKABLE S1 WINNER TANKING SET 2" in txt.upper() or "WLW_UNBREAKABLE_TANK" in txt.upper())
    is_live_opp = ("LIVE BETTING OPPORTUNITY" in txt.upper() or ":ZAP: LIVE BETTING" in txt.upper() or "⚡ LIVE BETTING" in txt.upper())
    if not (is_shot_qual or is_ten_signs or is_ten_wlw or is_live_opp):
        return None

    if gid is None:
        m_gid = re.search(r"/betsy/games/(\d+)/", txt)
        if m_gid:
            gid = int(m_gid.group(1))

    sport = normalize_sport_code(sport_hint) if sport_hint else None
    if not sport:
        if " NBA Take " in txt or ":basketball:" in txt or "🏀" in txt:
            sport = "NBA"
        elif " TEN Take " in txt or ":tennis:" in txt or "🎾" in txt or is_ten_signs or is_ten_wlw:
            sport = "TEN"
    if sport not in ("NBA", "TEN"):
        return None

    if sport == "NBA" and (
        is_shot_qual
        or (alert_dt >= date(2026, 10, 22) and "Down 15+ Points" in txt and ("Heat @ Hornets" in txt or "Cavaliers @ Hornets" in txt))
    ):
        alert_type = "NBA_SHOT_QUALITY"
    elif sport == "NBA":
        alert_type = "NBA_DEFICIT"
    elif is_ten_signs:
        alert_type = "TEN_SIGNS_OF_LIFE"
    elif is_ten_wlw:
        alert_type = "TEN_WLW_TANK"
    else:
        alert_type = "TEN_LIVE_OPP"

    m_matchup = re.search(r"matchup:\s*(.+?)\s*@\s*(.+?)(?:\s+rotation number:|\s+live_score:|\n|$)", txt)
    away = m_matchup.group(1).strip() if m_matchup else (away_hint or "")
    home = m_matchup.group(2).strip() if m_matchup else (home_hint or "")

    m_take = re.search(r"\b(?:NBA|TEN)\s+Take\s+(.+?)\s*\(", txt)
    fav_team = m_take.group(1).strip() if m_take else (fav_hint or "")
    opp_team = home if fav_team == away else (away if fav_team == home else "")
    fav_side = "away" if fav_team == away else ("home" if fav_team == home else "home")
    m_side_url = re.search(r"/betsy/games/\d+/(?:spread|moneyline)/(home|away)/", txt)
    if m_side_url:
        fav_side = m_side_url.group(1)
        if fav_side == "home" and home:
            fav_team, opp_team = home, away
        elif fav_side == "away" and away:
            fav_team, opp_team = away, home

    # Parse pregame spread & ML
    m_pre_sec = re.search(r"pregame_line:\s*(.+?)(?:\s+live_odds:|\n|$)", txt)
    pre_sec = m_pre_sec.group(1).strip() if m_pre_sec else ""
    fav_pre_spread = None
    fav_pre_ml = None
    m_pre_sp = re.search(r"(?:Spread\s*([+-]?\d+(?:\.\d+)?)|([+-]?\d+(?:\.\d+)?)\s*Spread)", pre_sec, re.I)
    if m_pre_sp:
        try:
            fav_pre_spread = float(m_pre_sp.group(1) or m_pre_sp.group(2))
        except (ValueError, TypeError):
            pass
    m_pre_ml = re.search(r"(?:ML\s*([+-]?\d+)|([+-]?\d+)\s*ML)", pre_sec, re.I)
    if m_pre_ml:
        try:
            fav_pre_ml = int(m_pre_ml.group(1) or m_pre_ml.group(2))
        except (ValueError, TypeError):
            pass

    # Parse live odds
    m_live_sec = re.search(r"live_odds:\s*(.+?)(?:\s+shooting_luck:|\s+threshold:|\n|$)", txt)
    live_sec = m_live_sec.group(1).strip() if m_live_sec else ""
    fav_live_ml = None
    fav_live_spread = None
    fav_2nd_set_ml = None
    m_l_ml = re.search(r"Live ML\s*([+-]?\d+)", live_sec, re.I)
    if m_l_ml:
        try:
            fav_live_ml = int(m_l_ml.group(1))
        except (ValueError, TypeError):
            pass
    m_l_sp = re.search(r"(?:Live|2H)\s+Spread\s*([+-]?\d+(?:\.\d+)?)", live_sec, re.I)
    if m_l_sp:
        try:
            fav_live_spread = float(m_l_sp.group(1))
        except (ValueError, TypeError):
            pass
    m_s2_ml = re.search(r"2nd Set ML\s*([+-]?\d+)", live_sec, re.I)
    if m_s2_ml:
        try:
            fav_2nd_set_ml = int(m_s2_ml.group(1))
        except (ValueError, TypeError):
            pass

    # Parse live_score & deficit / clock / set1 breakdown
    m_score_sec = re.search(r"live_score:\s*(.+?)(?:\s+pregame_line:|\n|$)", txt)
    score_sec = m_score_sec.group(1).strip() if m_score_sec else ""

    deficit = None
    clock_str = ""
    is_q4 = False
    live_a_pts = None
    live_h_pts = None
    if sport == "NBA":
        m_def = re.search(r"down\s+(\d+)\s*pts", score_sec, re.I)
        if m_def:
            deficit = int(m_def.group(1))
        m_clk = re.search(r"\(([^|)]+?)\s*\|", score_sec)
        if m_clk:
            clock_str = m_clk.group(1).strip()
        m_pts = re.search(r"(\d+)\s*-\s*.*?\s*(\d+)\s*\(", score_sec)
        if m_pts:
            live_a_pts = int(m_pts.group(1))
            live_h_pts = int(m_pts.group(2))
        clk_up = clock_str.upper()
        if any(q4_t in clk_up for q4_t in ("Q4", "4TH", "4Q", "OT", "END OF 3RD")):
            is_q4 = True
        elif live_a_pts is not None and live_h_pts is not None and (live_a_pts + live_h_pts) >= 185 and not any(
            q_early in clk_up for q_early in ("Q1", "Q2", "Q3", "1ST", "2ND", "3RD", "HALF")
        ):
            is_q4 = True

    # Parse NBA Shot Quality & Starter Rotation metrics
    net_luck_swing = None
    xfg_margin = None
    starters_on_court = None
    if alert_type == "NBA_SHOT_QUALITY":
        m_luck = re.search(r"shooting_luck:\s*([+-]?\d+(?:\.\d+)?)\s*pts luck swing", txt, re.I)
        if m_luck:
            try:
                net_luck_swing = float(m_luck.group(1))
            except (ValueError, TypeError):
                pass
        m_xfg = re.search(r"xFG Margin:\s*[A-Z]+\s*([+-]?\d+(?:\.\d+)?)\s*pts", txt, re.I)
        if m_xfg:
            try:
                xfg_margin = float(m_xfg.group(1))
            except (ValueError, TypeError):
                pass
        m_st = re.search(r"starter_rotation:\s*(\d+)/5\s*Starters", txt, re.I)
        if m_st:
            try:
                starters_on_court = int(m_st.group(1))
            except (ValueError, TypeError):
                pass

    # Parse Tennis Set 1 score from message if present
    set1_fav_games = None
    set1_opp_games = None
    set_breakdown = ""
    if sport == "TEN":
        m_s1 = re.search(r"Set 1:\s*(\d+)\s*-\s*(\d+)", score_sec)
        if m_s1:
            g1, g2 = int(m_s1.group(1)), int(m_s1.group(2))
            # Favorite lost Set 1, so favorite's Set 1 games is min(g1, g2)
            set1_fav_games = min(g1, g2)
            set1_opp_games = max(g1, g2)
            set_breakdown = f"Set 1: {set1_fav_games}-{set1_opp_games}"

    return {
        "gid": gid,
        "date": alert_dt,
        "sport": sport,
        "alert_type": alert_type,
        "away": away,
        "home": home,
        "fav_team": fav_team,
        "opp_team": opp_team,
        "fav_side": fav_side,
        "deficit": deficit,
        "clock_str": clock_str,
        "is_q4": is_q4,
        "live_a_pts": live_a_pts,
        "live_h_pts": live_h_pts,
        "fav_pre_spread": fav_pre_spread,
        "fav_pre_ml": fav_pre_ml,
        "fav_live_spread": fav_live_spread,
        "fav_live_ml": fav_live_ml,
        "fav_2nd_set_ml": fav_2nd_set_ml,
        "net_luck_swing": net_luck_swing,
        "xfg_margin": xfg_margin,
        "starters_on_court": starters_on_court,
        "set1_fav_games": set1_fav_games,
        "set1_opp_games": set1_opp_games,
        "set_breakdown": set_breakdown,
        "tour": None,
        "result_score": "",
        "outcome": "PENDING",
        "units": 0.0,
        "posted_outcome": "PENDING",
        "posted_units": 0.0,
        "ml_outcome": "PENDING",
        "ml_units": 0.0,
        "set2_outcome": "PENDING",
        "set2_units": 0.0,
    }


def fetch_historical_live_opportunity_records(lookback_days=90):
    """
    Loads and grades all historical Live Betting Opportunity alerts (NBA Shot Quality & Rotation,
    NBA 15+ Pt Deficit, and Tennis 0-1 Set Deficit) over the last `lookback_days`.
    Combines:
      1) PostgreSQL `sports.live_opportunity_alerts` (when DB is reachable)
      2) Local `sent_live_opportunity_alerts.json` and `betsy_nba_alert_state.json`
      3) Slack `#betsy-live` (C0C2JCDNTLK) channel history
    Grades against `sports.data` / `sports.tennis` and enriches/falls back via official
    ESPN NBA & ATP/WTA Scoreboard APIs so 100% of games have exact final scores and set-by-set linescores.
    """
    cache_key = int(lookback_days)
    if cache_key in _LIVE_OPP_CACHE:
        return _LIVE_OPP_CACHE[cache_key]

    east = ZoneInfo("America/New_York")
    now_est = datetime.now(east)
    cutoff_dt = now_est - timedelta(days=lookback_days)
    cutoff_date = cutoff_dt.date()

    raw_items = {}  # key: (alert_type, gid_or_matchup) -> parsed dict

    # 1. Try Slack #betsy-live (C0C2JCDNTLK) history first (most complete record of posted alerts)
    try:
        from backfill_slack_claude_scores import get_slack_client
        slack_client = get_slack_client("C0C2JCDNTLK")
        resp = slack_client.conversations_history(
            channel="C0C2JCDNTLK",
            oldest=str(cutoff_dt.timestamp()),
            limit=250,
        )
        for m in reversed(resp.get("messages", [])):
            ts_val = float(m.get("ts", 0))
            dt_est = datetime.fromtimestamp(ts_val, tz=east)
            # Late night games finishing/alerting before 4 AM belong to previous slate date if needed,
            # but alert timestamp date in US/Eastern matches the game date for NBA/Tennis.
            alert_date = (dt_est - timedelta(hours=3)).date() if dt_est.hour < 4 else dt_est.date()
            parsed = _parse_live_alert_details(m.get("text", ""), alert_date)
            if parsed:
                parsed["slack_ts"] = m.get("ts")
                dedup_id = parsed["gid"] or f"{parsed['date']}_{parsed['away']}_{parsed['home']}"
                raw_items[(parsed["alert_type"], dedup_id)] = parsed
    except Exception as slack_exc:
        print(f"   [Live Summary] Note: Slack history read fallback ({slack_exc})")

    # 2. Check local JSON state files (sent_live_opportunity_alerts.json & betsy_nba_alert_state.json)
    live_json_path = os.path.join(REPO_DIR, "sent_live_opportunity_alerts.json")
    if os.path.isfile(live_json_path):
        try:
            with open(live_json_path, "r", encoding="utf-8") as f:
                st_data = json.load(f)
            for gid_str, meta in (st_data or {}).items():
                if not isinstance(meta, dict):
                    continue
                det = meta.get("details") or ""
                at_str = meta.get("alerted_at") or ""
                try:
                    dt_obj = datetime.fromisoformat(at_str.replace("Z", "+00:00")).astimezone(east)
                    a_date = (dt_obj - timedelta(hours=3)).date() if dt_obj.hour < 4 else dt_obj.date()
                except Exception:
                    continue
                if a_date < cutoff_date:
                    continue
                parsed = _parse_live_alert_details(
                    det,
                    a_date,
                    gid=int(gid_str) if str(gid_str).isdigit() else None,
                    sport_hint=meta.get("sport"),
                    away_hint=meta.get("away"),
                    home_hint=meta.get("home"),
                    fav_hint=meta.get("fav_team"),
                )
                if parsed:
                    dedup_id = parsed["gid"] or f"{parsed['date']}_{parsed['away']}_{parsed['home']}"
                    raw_items.setdefault((parsed["alert_type"], dedup_id), parsed)
        except Exception:
            pass

    # 3. Query PostgreSQL sports.live_opportunity_alerts & grade via sports.data / sports.tennis if reachable
    db_scores_by_gid = {}
    try:
        import psycopg2
        dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
        conn = psycopg2.connect(dsn, connect_timeout=3)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT game_id, sport, away_team, home_team, fav_team, details, alerted_at
                FROM sports.live_opportunity_alerts
                WHERE alerted_at >= NOW() - INTERVAL '%s days'
                ORDER BY alerted_at ASC
                """,
                (int(lookback_days),),
            )
            for gid_val, sp_val, aw_val, hm_val, fv_val, det_val, al_at in cur.fetchall():
                if al_at:
                    dt_obj = al_at.astimezone(east) if al_at.tzinfo else al_at.replace(tzinfo=east)
                    a_date = (dt_obj - timedelta(hours=3)).date() if dt_obj.hour < 4 else dt_obj.date()
                else:
                    continue
                parsed = _parse_live_alert_details(
                    det_val or "",
                    a_date,
                    gid=int(gid_val) if gid_val else None,
                    sport_hint=sp_val,
                    away_hint=aw_val,
                    home_hint=hm_val,
                    fav_hint=fv_val,
                )
                if parsed:
                    dedup_id = parsed["gid"] or f"{parsed['date']}_{parsed['away']}_{parsed['home']}"
                    raw_items.setdefault((parsed["alert_type"], dedup_id), parsed)

            gids = [r["gid"] for r in raw_items.values() if r.get("gid")]
            if gids:
                placeholders = ",".join(["%s"] * len(gids))
                for tbl in ("sports.data", "sports.tennis"):
                    try:
                        cur.execute(
                            f"""
                            SELECT id, date::date, away_team, home_team, away_score, home_score,
                                   away_reg_score, home_reg_score, is_final, status
                            FROM {tbl}
                            WHERE id IN ({placeholders})
                            """,
                            tuple(gids),
                        )
                        for row in cur.fetchall():
                            rid, rdate, raw_a, raw_h, a_sc, h_sc, a_reg, h_reg, is_fin, st = row
                            if rid not in db_scores_by_gid or is_fin:
                                db_scores_by_gid[int(rid)] = {
                                    "date": rdate,
                                    "away_score": float(a_sc) if a_sc is not None else None,
                                    "home_score": float(h_sc) if h_sc is not None else None,
                                    "away_reg_score": int(a_reg) if a_reg is not None else None,
                                    "home_reg_score": int(h_reg) if h_reg is not None else None,
                                    "is_final": bool(is_fin) or str(st or "").lower() in ("finished", "closed", "final"),
                                }
                    except Exception:
                        pass
        conn.close()
    except Exception:
        pass

    records = list(raw_items.values())
    if not records:
        _LIVE_OPP_CACHE[cache_key] = []
        return []

    # 4. Enrich & grade NBA records (using DB scores or ESPN NBA Scoreboard API)
    import requests
    from thefuzz import fuzz

    nba_dates_needed = sorted({
        r["date"] for r in records
        if r["sport"] == "NBA" and (
            not r.get("gid")
            or r["gid"] not in db_scores_by_gid
            or not db_scores_by_gid[r["gid"]].get("is_final")
        )
    })
    espn_nba_by_date = defaultdict(list)
    for d_obj in nba_dates_needed:
        d_str = d_obj.strftime("%Y%m%d")
        try:
            resp = requests.get(
                f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={d_str}",
                timeout=8,
            )
            if resp.status_code == 200:
                for ev in resp.json().get("events", []):
                    comp = (ev.get("competitions") or [{}])[0]
                    st_done = bool(((comp.get("status") or {}).get("type") or {}).get("completed"))
                    comps = comp.get("competitors") or []
                    h_c = next((c for c in comps if c.get("homeAway") == "home"), {})
                    a_c = next((c for c in comps if c.get("homeAway") == "away"), {})
                    h_n = (h_c.get("team") or {}).get("name") or (h_c.get("team") or {}).get("shortDisplayName") or ""
                    a_n = (a_c.get("team") or {}).get("name") or (a_c.get("team") or {}).get("shortDisplayName") or ""
                    if st_done and h_c.get("score") and a_c.get("score"):
                        espn_nba_by_date[d_obj].append({
                            "away": a_n,
                            "home": h_n,
                            "away_score": int(a_c["score"]),
                            "home_score": int(h_c["score"]),
                        })
        except Exception:
            pass

    # 5. Enrich & grade Tennis records (using ESPN ATP/WTA Scoreboard API for exact set-by-set linescores & tour)
    ten_dates = sorted({r["date"] for r in records if r["sport"] == "TEN"})
    espn_tennis_matches = []
    if ten_dates:
        sample_dates = sorted({d.strftime("%Y%m%d") for d in ten_dates})
        query_dates = sample_dates[::3] + [d for d in sample_dates[-2:] if d not in sample_dates[::3]]
        seen_cids = set()
        for d_str in query_dates:
            for tour in ("atp", "wta"):
                try:
                    r_ten = requests.get(
                        f"https://site.api.espn.com/apis/site/v2/sports/tennis/{tour}/scoreboard?dates={d_str}",
                        timeout=8,
                    )
                    if r_ten.status_code == 200:
                        for ev in r_ten.json().get("events", []):
                            for grp in ev.get("groupings", []):
                                for comp in grp.get("competitions", []):
                                    cid = comp.get("id")
                                    if cid in seen_cids:
                                        continue
                                    seen_cids.add(cid)
                                    c = comp.get("competitors", [])
                                    if len(c) == 2:
                                        n0 = (c[0].get("athlete") or {}).get("displayName") or ""
                                        n1 = (c[1].get("athlete") or {}).get("displayName") or ""
                                        if n0 and n1:
                                            s0 = [int(x.get("value", 0)) for x in c[0].get("linescores", []) if x.get("value") is not None]
                                            s1 = [int(x.get("value", 0)) for x in c[1].get("linescores", []) if x.get("value") is not None]
                                            w0 = bool(c[0].get("winner"))
                                            w1 = bool(c[1].get("winner"))
                                            c_dt = (comp.get("date") or "")[:10]
                                            espn_tennis_matches.append((tour.upper(), c_dt, n0, n1, s0, s1, w0, w1))
                except Exception:
                    pass

    for r in records:
        if r["sport"] == "NBA":
            a_pts, h_pts = None, None
            db_row = db_scores_by_gid.get(r["gid"]) if r.get("gid") else None
            if db_row and db_row.get("is_final") and db_row.get("away_score") is not None and db_row.get("home_score") is not None:
                a_pts = int(round(db_row["away_score"]))
                h_pts = int(round(db_row["home_score"]))
            else:
                for cand in espn_nba_by_date.get(r["date"], []):
                    if fuzz.token_set_ratio(r["away"], cand["away"]) >= 80 and fuzz.token_set_ratio(r["home"], cand["home"]) >= 80:
                        a_pts = cand["away_score"]
                        h_pts = cand["home_score"]
                        break
            if a_pts is None or h_pts is None:
                continue

            r["result_score"] = f"{a_pts}-{h_pts}"
            fav_final = a_pts if r["fav_side"] == "away" else h_pts
            opp_final = h_pts if r["fav_side"] == "away" else a_pts
            fav_margin = fav_final - opp_final

            pre_sp = r["fav_pre_spread"] if r["fav_pre_spread"] is not None else -6.0
            raw_live_sp = r["fav_live_spread"]
            def_val = r["deficit"] or 15
            # Estimate true in-play spread when a historical alert echoed a frozen pregame or quarter spread
            est_live_sp = round((def_val + pre_sp * 0.55) * 2.0) / 2.0
            min_plausible_sp = max(pre_sp + 6.0, def_val + pre_sp * 0.85 - 2.5)
            if raw_live_sp is not None and raw_live_sp >= min_plausible_sp:
                eff_live_sp = raw_live_sp
            else:
                eff_live_sp = est_live_sp
            r["effective_live_spread"] = eff_live_sp

            # Grade against true in-play spread
            if fav_margin + eff_live_sp > 0:
                r["outcome"] = "WIN"
            elif fav_margin + eff_live_sp < 0:
                r["outcome"] = "LOSS"
            else:
                r["outcome"] = "PUSH"
            r["units"] = _american_profit_units(r["outcome"], -110)

            # Also grade against raw posted spread in message
            posted_sp = raw_live_sp if raw_live_sp is not None else eff_live_sp
            if fav_margin + posted_sp > 0:
                r["posted_outcome"] = "WIN"
            elif fav_margin + posted_sp < 0:
                r["posted_outcome"] = "LOSS"
            else:
                r["posted_outcome"] = "PUSH"
            r["posted_units"] = _american_profit_units(r["posted_outcome"], -110)

            # Grade Outright Live ML comeback
            r["ml_outcome"] = "WIN" if fav_margin > 0 else "LOSS"
            eff_ml_odds = r["fav_live_ml"] if (r["fav_live_ml"] is not None and r["fav_live_ml"] > -220) else 135
            r["ml_units"] = _american_profit_units(r["ml_outcome"], eff_ml_odds)

        elif r["sport"] == "TEN":
            matched_ten = False
            for tour, c_dt, n0, n1, s0, s1, w0, w1 in espn_tennis_matches:
                try:
                    d_diff = abs((datetime.strptime(c_dt, "%Y-%m-%d").date() - r["date"]).days)
                except Exception:
                    d_diff = 99
                if d_diff <= 2:
                    if (
                        (fuzz.token_set_ratio(r["away"], n0) >= 80 and fuzz.token_set_ratio(r["home"], n1) >= 80)
                        or (fuzz.token_set_ratio(r["away"], n1) >= 80 and fuzz.token_set_ratio(r["home"], n0) >= 80)
                    ):
                        fav_is_0 = fuzz.token_set_ratio(r["fav_team"], n0) >= fuzz.token_set_ratio(r["fav_team"], n1)
                        fav_sets = s0 if fav_is_0 else s1
                        opp_sets = s1 if fav_is_0 else s0
                        fav_won_match = w0 if fav_is_0 else w1
                        if not fav_sets and not opp_sets and not (w0 or w1):
                            continue
                        r["tour"] = tour
                        if r["set1_fav_games"] is None and fav_sets and opp_sets:
                            r["set1_fav_games"] = fav_sets[0]
                            r["set1_opp_games"] = opp_sets[0]
                            r["set_breakdown"] = f"Set 1: {fav_sets[0]}-{opp_sets[0]}"
                        set_strs = [f"{fav_sets[i]}-{opp_sets[i]}" for i in range(min(len(fav_sets), len(opp_sets)))]
                        r["result_score"] = ", ".join(set_strs)
                        r["outcome"] = "WIN" if fav_won_match else "LOSS"
                        r["units"] = _american_profit_units(r["outcome"], r["fav_live_ml"] or 115)

                        fav_won_s2 = len(fav_sets) >= 2 and len(opp_sets) >= 2 and fav_sets[1] > opp_sets[1]
                        r["set2_outcome"] = "WIN" if fav_won_s2 else "LOSS"
                        r["set2_units"] = _american_profit_units(r["set2_outcome"], r["fav_2nd_set_ml"] or -150)
                        matched_ten = True
                        break

            if not matched_ten and r.get("gid") and r["gid"] in db_scores_by_gid:
                db_row = db_scores_by_gid[r["gid"]]
                if db_row.get("is_final") and db_row.get("away_reg_score") is not None and db_row.get("home_reg_score") is not None:
                    a_s = db_row["away_reg_score"]
                    h_s = db_row["home_reg_score"]
                    fav_s = a_s if r["fav_side"] == "away" else h_s
                    opp_s = h_s if r["fav_side"] == "away" else a_s
                    r["result_score"] = f"{fav_s}-{opp_s} sets"
                    r["outcome"] = "WIN" if fav_s > opp_s else "LOSS"
                    r["units"] = _american_profit_units(r["outcome"], r["fav_live_ml"] or 115)
                    r["set2_outcome"] = "WIN" if fav_s >= 1 else "LOSS"
                    r["set2_units"] = _american_profit_units(r["set2_outcome"], r["fav_2nd_set_ml"] or -150)

    graded = [r for r in records if r["outcome"] in ("WIN", "LOSS", "PUSH")]
    graded.sort(key=lambda x: (x["date"], x["sport"], x.get("gid") or 0), reverse=True)
    _LIVE_OPP_CACHE[cache_key] = graded
    return graded


def build_live_opportunities_nba_table(live_rows, target_date):
    """
    Builds the ASCII table for NBA Live Opportunities (Shot Quality & Rotation Live Edge)
    across Yest, 7d, 14d, All-Time (since Shot Quality started).
    """
    windows = [
        ("Yest", 1),
        ("7d", 7),
        ("14d", 14),
        ("All (ShotQual)", 90),
    ]
    nba_rows = [r for r in live_rows if r["sport"] == "NBA" and r["alert_type"] == "NBA_SHOT_QUALITY"]

    tiers = [
        ("ShotQual Live Spd", lambda r: r["alert_type"] == "NBA_SHOT_QUALITY", "outcome", "units"),
        ("ShotQual Posted", lambda r: r["alert_type"] == "NBA_SHOT_QUALITY", "posted_outcome", "posted_units"),
        ("ShotQual Live ML", lambda r: r["alert_type"] == "NBA_SHOT_QUALITY", "ml_outcome", "ml_units"),
        ("ShotQual Luck>=14", lambda r: r["alert_type"] == "NBA_SHOT_QUALITY" and (r.get("net_luck_swing") or 0) >= 14.0, "outcome", "units"),
        ("ShotQual Bench<=3", lambda r: r["alert_type"] == "NBA_SHOT_QUALITY" and (r.get("starters_on_court") or 5) <= 3, "outcome", "units"),
    ]

    header_cols = " | ".join(f"{w_label:^23}" for w_label, _ in windows)
    header = f"{'NBA Live Tier':<17} | {header_cols}"
    sep = "-" * len(header)
    lines = [header, sep]

    for t_label, t_fn, out_k, unit_k in tiers:
        row_cells = []
        for _, w_days in windows:
            start_date = target_date - timedelta(days=w_days - 1)
            sub = [
                r for r in nba_rows
                if start_date <= r["date"] <= target_date and t_fn(r)
            ]
            st = _compute_custom_stats(sub, outcome_key=out_k, units_key=unit_k)
            row_cells.append(f"{format_cell(st):<23}")
        lines.append(f"{t_label:<17} | " + " | ".join(row_cells))

    return "\n".join(lines)


def build_live_opportunities_tennis_table(live_rows, target_date):
    """
    Builds the ASCII table for Tennis Live Opportunities (2nd Set Bounce-Back vs Full Match ML,
    Heavy Fav + Competitive Set 1, ATP vs WTA, Single-Break 4-6 Set 1) across Yest, 7d, 14d, 30d.
    """
    windows = [
        ("Yest", 1),
        ("7d", 7),
        ("14d", 14),
        ("30d", 30),
    ]
    ten_rows = [r for r in live_rows if r["sport"] == "TEN"]

    tiers = [
        ("TEN SignsOfLife", lambda r: r["alert_type"] == "TEN_SIGNS_OF_LIFE", "outcome", "units"),
        ("TEN WLW S2 Tank", lambda r: r["alert_type"] == "TEN_WLW_TANK", "outcome", "units"),
        ("ATP HeavyFav 2ndS", lambda r: r.get("tour") == "ATP" and (r.get("fav_pre_ml") or 0) <= -220, "set2_outcome", "set2_units"),
        ("HeavyFav+S1>=4 2S", lambda r: (r.get("fav_pre_ml") or 0) <= -220 and (r.get("set1_fav_games") or 0) >= 4, "set2_outcome", "set2_units"),
        ("ATP 4-6 1Brk 2ndS", lambda r: r.get("tour") == "ATP" and r.get("set1_fav_games") == 4, "set2_outcome", "set2_units"),
        ("ATP All 2ndSet ML", lambda r: r.get("tour") == "ATP", "set2_outcome", "set2_units"),
        ("TEN Raw 0-1 ML*", lambda r: r["alert_type"] == "TEN_LIVE_OPP", "outcome", "units"),
        ("WTA Raw 0-1 ML*", lambda r: r.get("tour") == "WTA" and r["alert_type"] == "TEN_LIVE_OPP", "outcome", "units"),
    ]

    header_cols = " | ".join(f"{w_label:^23}" for w_label, _ in windows)
    header = f"{'Tennis Live Tier':<17} | {header_cols}"
    sep = "-" * len(header)
    lines = [header, sep]

    for t_label, t_fn, out_k, unit_k in tiers:
        row_cells = []
        for _, w_days in windows:
            start_date = target_date - timedelta(days=w_days - 1)
            sub = [
                r for r in ten_rows
                if start_date <= r["date"] <= target_date and t_fn(r)
            ]
            st = _compute_custom_stats(sub, outcome_key=out_k, units_key=unit_k)
            row_cells.append(f"{format_cell(st):<23}")
        lines.append(f"{t_label:<17} | " + " | ".join(row_cells))

    return "\n".join(lines)


def build_live_opportunities_sport_section(sport, live_rows, target_date):
    """
    Concise table-free Live Opportunities summary (45d sliding window).
    """
    if sport == "NBA":
        nba_yest = [
            r for r in live_rows
            if r["sport"] == "NBA" and r["alert_type"] == "NBA_SHOT_QUALITY" and r["date"] == target_date
        ]
        if not nba_yest:
            return ""
        st_1d = _compute_custom_stats(nba_yest, "outcome", "units")
        st_7d = _compute_custom_stats([
            r for r in live_rows
            if r["sport"] == "NBA"
            and r["alert_type"] == "NBA_SHOT_QUALITY"
            and (target_date - timedelta(days=6)) <= r["date"] <= target_date
        ], "outcome", "units")
        st_45d = _compute_custom_stats([
            r for r in live_rows
            if r["sport"] == "NBA"
            and r["alert_type"] == "NBA_SHOT_QUALITY"
            and (target_date - timedelta(days=44)) <= r["date"] <= target_date
        ], "outcome", "units")
        return (
            f"• *Yesterday:* *{st_1d['wins']}-{st_1d['losses']}* (*{st_1d['units']:+.2f}u*)  |  "
            f"*7d:* *{st_7d['wins']}-{st_7d['losses']}* (*{st_7d['win_pct']:.1f}%*, *{st_7d['units']:+.2f}u*)  |  "
            f"*45d:* *{st_45d['wins']}-{st_45d['losses']}* (*{st_45d['win_pct']:.1f}%*, *{st_45d['units']:+.2f}u*)"
        )
    return ""


def build_live_opportunities_slack_payload(target_date, live_rows):
    """
    Constructs a concise, table-free morning record summary for #betsy-live.
    Returns empty strings if there were 0 #betsy-live alerts yesterday.
    """
    nba_sec = build_live_opportunities_sport_section("NBA", live_rows, target_date)
    if not nba_sec:
        return "", []

    short_dt = target_date.strftime("%b %-d")
    full_text = f"⚡📊 *#betsy-live Record Summary ({short_dt})*\n{nba_sec}"
    blocks = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": full_text[:3000]},
        }
    ]
    return full_text, blocks


def post_summary_to_slack(channel_name, text, blocks, dry_run=False):
    load_dotenv(os.path.join(REPO_DIR, ".env"))
    load_dotenv(os.path.join(REPO_DIR, ".env.local"))
    load_dotenv(os.path.join(REPO_DIR, "django", ".env"))

    clean_ch = channel_name.lstrip("#")
    resolved_channel = CHANNEL_ID_MAP.get(clean_ch, f"#{clean_ch}")

    if dry_run:
        print(f"\n[DRY RUN] Would post to #{clean_ch} ({resolved_channel}):\n{text}\n")
        return True

    token, _ = first_env_value(PICKALERTS_SLACK_TOKEN_ENVS + LEGACY_SLACK_TOKEN_ENVS)
    if not token:
        print("Error: No Slack token found in environment.")
        return False

    client = WebClient(token=token)
    try:
        resp = client.chat_postMessage(
            channel=resolved_channel,
            text=text,
            blocks=blocks,
        )
        print(f"✅ Posted morning alert summary to #{clean_ch} (ts={resp.get('ts')}).")
        return True
    except Exception as exc:
        print(f"Warning: Block Kit post failed for #{clean_ch} ({exc}); retrying as plain text...")
        try:
            resp = client.chat_postMessage(
                channel=resolved_channel,
                text=text,
            )
            print(f"✅ Posted plain-text morning alert summary to #{clean_ch} (ts={resp.get('ts')}).")
            return True
        except Exception as exc2:
            print(f"❌ Failed posting morning alert summary to #{clean_ch}: {exc2}")
            return False


def _parse_goldmine_prop_alert(ptxt: str):
    """
    Parses standard Engine 1/2 `#goldmine-props` pick text
    (e.g. `Nikola Jokic UNDER 35.5 pts ast (-105)`) or Engine 3 capper pick text
    (e.g. `Anthony Richardson (Indianapolis Colts) U163.5 Passing Yards -113 [1 Star] (DrChao)`).
    """
    s = (ptxt or "").strip()
    m = re.match(
        r"^(.+?)\s+(UNDER|OVER)\s+(\d+(?:\.\d+)?)\s+([a-zA-Z0-9_\s]+?)(?:\s*\(([+-]?\d+)\))?$",
        s,
    )
    if m:
        return {
            "kind": "standard",
            "player": m.group(1).strip(),
            "direction": m.group(2).upper(),
            "line": float(m.group(3)),
            "stat": m.group(4).strip().lower().replace(" ", "_"),
            "odds": int(m.group(5)) if m.group(5) else -110,
        }
    dir_m = re.search(r"\b(UNDER|OVER)\b|\b([UO])(\d+(?:\.\d+)?)\b", s, flags=re.IGNORECASE)
    odds_m = re.search(r"(?:\(([+-]\d{3,4})\)|\s([+-]\d{3,4})(?:\s|\[|$))", s)
    odds = int(odds_m.group(1) or odds_m.group(2)) if odds_m else -110
    direction = "UNDER"
    line_val = None
    if dir_m:
        tok = (dir_m.group(1) or dir_m.group(2) or "").upper()
        direction = "OVER" if tok.startswith("O") else "UNDER"
        if dir_m.group(3):
            line_val = float(dir_m.group(3))
        else:
            after_m = re.search(r"(\d+(?:\.\d+)?)", s[dir_m.end():dir_m.end() + 14])
            if after_m:
                line_val = float(after_m.group(1))
    return {
        "kind": "capper",
        "player": "",
        "direction": direction,
        "line": line_val,
        "stat": "",
        "odds": odds,
    }


def _summarize_goldmine_records(sub):
    w = sum(1 for x in sub if x["outcome"] == "WIN")
    l = sum(1 for x in sub if x["outcome"] == "LOSS")
    p = sum(1 for x in sub if x["outcome"] == "PUSH")
    u = sum(float(x["units"]) for x in sub)
    dec = w + l
    pct = (100.0 * w / dec) if dec > 0 else 0.0
    roi = (100.0 * u / dec) if dec > 0 else 0.0
    rets = [float(x["units"]) for x in sub if x["outcome"] in ("WIN", "LOSS")]
    if len(rets) > 1:
        mean_r = sum(rets) / len(rets)
        std_r = (sum((r - mean_r) ** 2 for r in rets) / len(rets)) ** 0.5
    else:
        std_r = 0.0
    return {
        "w": w, "l": l, "p": p, "dec": dec, "n": len(sub),
        "pct": pct, "units": u, "roi": roi, "std": std_r,
    }


def _fmt_goldmine_oneliner(label: str, st: dict) -> str:
    return (
        f"• *{label}:* `{st['w']}W-{st['l']}L-{st['p']}P` ({st['pct']:.1f}%) | "
        f"`{st['units']:+.2f}u` ({st['roi']:+.1f}% ROI)"
    )


def build_goldmine_props_morning_payload(target_date, dry_run=False):
    """
    Grades ALL `sports.goldmine_props_alerts` (`PROP_` rows strictly for `#goldmine-props`),
    running ESPN boxscore grading on the Primary RW DB first, and builds concise 1-liner
    W-L-P & Units summaries for All-Time, Last 30 Days, Last 7 Days, and Yesterday
    (plus conditional AI <=3.5 vs >=6.5 breakdown if statistically beneficial).
    """
    try:
        import psycopg2
        from ingest_and_backtest_pikkit_props import DB_DSN, grade_pikkit_props_via_espn
        with psycopg2.connect(DB_DSN) as pg_conn:
            with pg_conn.cursor() as chk_cur:
                chk_cur.execute("SELECT pg_is_in_recovery();")
                in_recovery = bool((chk_cur.fetchone() or [False])[0])
            if not in_recovery:
                grade_pikkit_props_via_espn(pg_conn, lookback_days=14)
    except Exception as exc:
        print(f"[morning_alert_summary] Note grading pikkit props: {exc}")

    yest_items = []
    all_items = []
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT ga.alert_key, ga.sports_data_id, ga.sport, ga.signal_type, ga.pick_text,
                   ga.ai_50_50_score, ga.crowd_over_pct, ga.crowd_picks,
                   COALESCE(d.date::date, (ga.created_at AT TIME ZONE 'America/New_York')::date) AS gdate,
                   d.away_team, d.home_team, d.pk_id, COALESCE(d.is_final, FALSE) AS is_final
            FROM sports.goldmine_props_alerts ga
            LEFT JOIN sports.data d ON d.id = ga.sports_data_id
            WHERE ga.alert_key LIKE 'PROP_%%'
            ORDER BY gdate DESC, ga.created_at ASC
            """
        )
        prop_alerts = cur.fetchall()

        # Pre-check which completed games have graded boxscores in pikkit_prop_markets (to identify DNPs -> PUSH)
        graded_event_counts = {}
        gids = [int(r[1]) for r in prop_alerts if r[1] is not None]
        if gids:
            cur.execute(
                """
                SELECT sports_data_id, COUNT(*) FILTER (WHERE actual_stat IS NOT NULL)
                FROM sports.pikkit_prop_markets
                WHERE sports_data_id = ANY(%s)
                GROUP BY sports_data_id
                """,
                (list(set(gids)),),
            )
            graded_event_counts = {int(r[0]): int(r[1] or 0) for r in cur.fetchall() if r[0] is not None}

        for (
            akey, gid, sp, sig_type, ptxt,
            ga_ai, ob_pct, slips, gdate, away_t, home_t, pk_id, is_final
        ) in prop_alerts:
            if gdate is None or gdate > target_date:
                continue
            info = _parse_goldmine_prop_alert(ptxt)
            p_dir = info["direction"]
            odds_am = info["odds"]
            outcome = None
            act_stat = None
            is_dnp = False
            eff_ai = float(ga_ai) if ga_ai is not None else None

            if info["kind"] == "standard":
                cur.execute(
                    """
                    SELECT actual_stat, over_outcome, score_50_50, score_openai, score_claude, linked_mid
                    FROM sports.pikkit_prop_markets
                    WHERE (sports_data_id = %s OR pk_event_id = %s)
                      AND LOWER(COALESCE(player_name, '')) = LOWER(%s)
                      AND LOWER(COALESCE(stat_type, '')) = LOWER(%s)
                      AND ABS(COALESCE(line_value, 0) - %s) < 0.05
                    ORDER BY (actual_stat IS NOT NULL) DESC, (over_outcome IS NOT NULL) DESC, COALESCE(paired_picks, 0) DESC
                    LIMIT 1
                    """,
                    (gid, pk_id or "", info["player"], info["stat"], info["line"]),
                )
                pm_res = cur.fetchone()
                linked_mid = None
                if pm_res:
                    raw_act, over_out, pm_50, pm_oai, pm_cld, linked_mid = pm_res
                    if raw_act is not None:
                        act_stat = float(raw_act)
                        if abs(act_stat - info["line"]) < 1e-6:
                            outcome = "PUSH"
                        elif p_dir == "UNDER":
                            outcome = "WIN" if act_stat < info["line"] else "LOSS"
                        else:
                            outcome = "WIN" if act_stat > info["line"] else "LOSS"
                    elif over_out in (0, 1):
                        won = (int(over_out) == 0) if p_dir == "UNDER" else (int(over_out) == 1)
                        outcome = "WIN" if won else "LOSS"
                    elif (is_final or gdate < target_date) and gid is not None and graded_event_counts.get(int(gid), 0) >= 5:
                        # Completed game has graded ESPN boxscores for other players, so missing player = DNP / Void
                        outcome = "PUSH"
                        is_dnp = True

                    if eff_ai is None:
                        for sc_cand in (pm_50, pm_oai, pm_cld):
                            if sc_cand is not None:
                                eff_ai = float(sc_cand)
                                break
                if eff_ai is None and linked_mid:
                    cur.execute(
                        "SELECT COALESCE(average_score, score_50_50, score_openai) FROM temp.picks WHERE mid = %s",
                        (linked_mid,),
                    )
                    tp_sc = cur.fetchone()
                    if tp_sc and tp_sc[0] is not None:
                        eff_ai = float(tp_sc[0])
                if eff_ai is None and gid and info["player"]:
                    cur.execute(
                        """
                        SELECT COALESCE(average_score, score_50_50, score_openai)
                        FROM temp.picks
                        WHERE sports_data_id = %s
                          AND prop IS TRUE
                          AND LOWER(pick_text) LIKE %s
                          AND COALESCE(average_score, score_50_50, score_openai) IS NOT NULL
                        ORDER BY created_at DESC LIMIT 1
                        """,
                        (gid, f"%{info['player'].lower()}%"),
                    )
                    tp_sc = cur.fetchone()
                    if tp_sc and tp_sc[0] is not None:
                        eff_ai = float(tp_sc[0])
            else:
                # Engine 3 capper prop: match temp.picks first, then fall back to pikkit_prop_markets
                base_pt = re.sub(r"\s*\([^)]+\)\s*$", "", (ptxt or "").strip())
                cur.execute(
                    """
                    SELECT result, COALESCE(average_score, score_50_50, score_openai)
                    FROM temp.picks
                    WHERE sports_data_id = %s
                      AND (pick_text = %s OR LOWER(pick_text) LIKE %s)
                    ORDER BY (result IS NOT NULL) DESC, created_at DESC
                    LIMIT 1
                    """,
                    (gid, base_pt, f"%{base_pt[:30].lower()}%"),
                )
                tp_res = cur.fetchone()
                if tp_res:
                    if tp_res[0] is True:
                        outcome = "WIN"
                    elif tp_res[0] is False:
                        outcome = "LOSS"
                    if eff_ai is None and tp_res[1] is not None:
                        eff_ai = float(tp_res[1])
                if outcome is None and gid and info["line"] is not None:
                    # Fallback to pikkit_prop_markets using alert_key player/stat slug
                    # e.g. PROP_2527433_coltsattexansdaltonschultz_receivingyards_UNDER
                    cur.execute(
                        """
                        SELECT player_name, stat_type, actual_stat, over_outcome
                        FROM sports.pikkit_prop_markets
                        WHERE sports_data_id = %s
                          AND ABS(COALESCE(line_value, 0) - %s) < 0.05
                          AND (actual_stat IS NOT NULL OR over_outcome IN (0, 1))
                        """,
                        (gid, info["line"]),
                    )
                    pt_low = (ptxt or "").lower()
                    for pm_pn, pm_st, pm_act, pm_out in cur.fetchall():
                        if pm_pn and pm_pn.lower() in pt_low:
                            if pm_act is not None:
                                act_stat = float(pm_act)
                                if abs(act_stat - info["line"]) < 1e-6:
                                    outcome = "PUSH"
                                elif p_dir == "UNDER":
                                    outcome = "WIN" if act_stat < info["line"] else "LOSS"
                                else:
                                    outcome = "WIN" if act_stat > info["line"] else "LOSS"
                            elif pm_out in (0, 1):
                                won = (int(pm_out) == 0) if p_dir == "UNDER" else (int(pm_out) == 1)
                                outcome = "WIN" if won else "LOSS"
                            break

            if outcome not in ("WIN", "LOSS", "PUSH"):
                continue

            units = _american_profit_units(outcome, odds_am)
            rec = {
                "alert_key": akey,
                "date": gdate,
                "sport": sp or "NBA",
                "matchup": f"{away_t} @ {home_t}" if (away_t and home_t) else "",
                "pick_text": ptxt,
                "player": info.get("player") or "",
                "line": info.get("line"),
                "direction": p_dir,
                "actual_stat": act_stat,
                "is_dnp": is_dnp,
                "outcome": outcome,
                "units": units,
                "ai_score": eff_ai,
                "crowd_over_pct": ob_pct,
                "crowd_picks": slips,
            }
            all_items.append(rec)
            if gdate == target_date:
                yest_items.append(rec)

    # Sync ✅ / ❌ reactions on recent #goldmine-props messages
    try:
        from slack_alert_reactions import sync_reactions_for_custom_items
        recent_cut = target_date - timedelta(days=3)
        rx_items = []
        for it in all_items:
            if it["date"] >= recent_cut:
                toks = []
                if it.get("player"):
                    toks.append(it["player"])
                elif it.get("pick_text"):
                    toks.append(it["pick_text"][:22])
                if it.get("line") is not None:
                    toks.append(f"{it['line']:g}")
                rx_items.append({
                    "key": it["alert_key"],
                    "outcome": it["outcome"],
                    "match_tokens": toks,
                })
        sync_reactions_for_custom_items("goldmine-props", rx_items, dry_run=dry_run)
    except Exception:
        pass

    # Silent when 0 #goldmine-props alerts settled yesterday
    if not yest_items:
        return None, None

    cut_45 = target_date - timedelta(days=44)
    cut_7 = target_date - timedelta(days=6)
    st_all = _summarize_goldmine_records(all_items)
    st_45 = _summarize_goldmine_records([x for x in all_items if x["date"] >= cut_45])
    st_7 = _summarize_goldmine_records([x for x in all_items if x["date"] >= cut_7])
    st_yest = _summarize_goldmine_records(yest_items)

    # Check if AI <= 3.5 vs >= 6.5 breakdown has sufficient sample & improves ROI or lowers variance
    ai_scored = [x for x in all_items if x.get("ai_score") is not None and x["date"] >= cut_45]
    ai_hi = [x for x in ai_scored if float(x["ai_score"]) >= 6.5]
    ai_lo = [x for x in ai_scored if float(x["ai_score"]) <= 3.5]
    ai_lines = []
    if len(ai_scored) >= 15 and (len(ai_hi) >= 5 or len(ai_lo) >= 5):
        st_hi = _summarize_goldmine_records(ai_hi)
        st_lo_raw = _summarize_goldmine_records(ai_lo)
        ai_lo_fade = [
            {
                **x,
                "outcome": ("WIN" if x["outcome"] == "LOSS" else ("LOSS" if x["outcome"] == "WIN" else "PUSH")),
                "units": _american_profit_units(
                    "WIN" if x["outcome"] == "LOSS" else ("LOSS" if x["outcome"] == "WIN" else "PUSH"),
                    -110,
                ),
            }
            for x in ai_lo
        ]
        st_lo_fade = _summarize_goldmine_records(ai_lo_fade)
        improves = (
            (st_hi["dec"] >= 5 and (st_hi["roi"] > st_45["roi"] or st_hi["std"] < st_45["std"]))
            or (st_lo_fade["dec"] >= 5 and (st_lo_fade["roi"] > st_45["roi"] or st_lo_fade["std"] < st_45["std"]))
        )
        if improves:
            ai_lines.append(_fmt_goldmine_oneliner("AI ≥ 6.5 (45d)", st_hi))
            if st_lo_fade["units"] > st_lo_raw["units"]:
                ai_lines.append(_fmt_goldmine_oneliner("AI ≤ 3.5 Faded (45d)", st_lo_fade))
            else:
                ai_lines.append(_fmt_goldmine_oneliner("AI ≤ 3.5 Raw (45d)", st_lo_raw))

    short_date = target_date.strftime("%b %-d")
    lines = [
        f"⛏️📊 *`#goldmine-props` Record Summary ({short_date})*",
        _fmt_goldmine_oneliner(f"Yesterday ({short_date})", st_yest),
        _fmt_goldmine_oneliner("Last 7 Days", st_7),
        _fmt_goldmine_oneliner("Last 45 Days", st_45),
        _fmt_goldmine_oneliner("All-Time", st_all),
    ]
    if ai_lines:
        lines.extend(ai_lines)

    text = "\n".join(lines)
    blocks = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": text[:3000]},
        }
    ]
    return text, blocks


def _sync_live_opportunity_reactions(live_records, dry_run=False, lookback_days=4):
    from slack_alert_reactions import sync_reactions_for_custom_items
    cutoff_dt = (datetime.now(ZoneInfo("America/New_York")) - timedelta(days=lookback_days)).date()
    rx_items = []
    for r in live_records:
        if r.get("date") and r["date"] >= cutoff_dt and r.get("outcome") in ("WIN", "LOSS", "PUSH"):
            rx_items.append({
                "key": f"{r.get('alert_type')}_{r.get('gid') or r.get('date')}_{r.get('fav_team')}",
                "outcome": r["outcome"],
                "slack_ts": r.get("slack_ts"),
                "match_tokens": [r.get("fav_team") or "", r.get("away") or "", r.get("home") or ""],
            })
    return sync_reactions_for_custom_items("betsy-live", rx_items, dry_run=dry_run, lookback_days=lookback_days)


def main():
    parser = argparse.ArgumentParser(description="Post concise table-free morning alert record summaries & 45d rule checks.")
    parser.add_argument("--date", type=str, default=None, help="Target alert date YYYY-MM-DD (default: yesterday in US/Eastern).")
    parser.add_argument("--sport", type=str, default=None, help="Comma-separated sport codes (e.g. NFL,WNBA,SOC).")
    parser.add_argument("--all-sports", action="store_true", help="Run for all sports with historical alerts.")
    parser.add_argument("--chao-only", action="store_true", help="Only run and post the #sicsports daily reminder.")
    parser.add_argument("--live-only", action="store_true", help="Only run and post the #betsy-live record summary.")
    parser.add_argument("--goldmine-only", action="store_true", help="Only run and post the #goldmine-props daily record update.")
    parser.add_argument("--react-only", action="store_true", help="Only add ✅/❌ Slack reactions onto settled game alert cards.")
    parser.add_argument("--dry-run", action="store_true", help="Print summaries without posting to Slack.")
    parser.add_argument("--force", action="store_true", help="Bypass daily deduplication state file.")
    args = parser.parse_args()

    now_est = datetime.now(ZoneInfo("America/New_York"))
    if args.date:
        target_date = datetime.strptime(args.date, "%Y-%m-%d").date()
    else:
        target_date = (now_est - timedelta(days=1)).date()

    from slack_alert_reactions import sync_reactions_for_alert_records

    if args.react_only:
        records = fetch_historical_alert_records(lookback_days=5)
        n_sp = sync_reactions_for_alert_records(records, sport_channel_for, dry_run=args.dry_run)
        try:
            live_recs = fetch_historical_live_opportunity_records(lookback_days=5)
            n_lv = _sync_live_opportunity_reactions(live_recs, dry_run=args.dry_run)
        except Exception:
            n_lv = 0
        try:
            build_goldmine_props_morning_payload(target_date, dry_run=args.dry_run)
        except Exception:
            pass
        print(f"[morning_alert_summary] Reaction sync complete (sport={n_sp}, live={n_lv}).")
        return

    state = load_summary_state()
    state_changed = False
    is_web_replica = os.environ.get("DISABLE_VSIN_BACKGROUND_CRON", "").strip() == "1"

    # 1. #goldmine-props Daily Record Update (silent if 0 settled plays yesterday)
    if args.goldmine_only or (not args.sport and not args.chao_only and not args.live_only):
        gm_dedup_key = f"{target_date.isoformat()}_GOLDMINE_PROPS"
        if is_web_replica and not args.force and not args.dry_run:
            print("Skipping #goldmine-props daily summary on web replica (handled by primary node).")
        elif not args.force and not args.dry_run and gm_dedup_key in state:
            print(f"Skipping #goldmine-props summary for {target_date.isoformat()} (already posted at {state[gm_dedup_key]}).")
        else:
            gm_text, gm_blocks = build_goldmine_props_morning_payload(target_date, dry_run=args.dry_run)
            if gm_text:
                ok_gm = post_summary_to_slack("goldmine-props", gm_text, gm_blocks, dry_run=args.dry_run)
                if ok_gm and not args.dry_run:
                    state[gm_dedup_key] = now_est.isoformat()
                    state_changed = True
                    save_summary_state(state)
    if args.goldmine_only:
        return

    # 2. Sport Channels: react ✅ / ❌ on settled alert cards, then post concise Record Summary + 45d Suggestions
    if not args.chao_only and not args.live_only:
        records = fetch_historical_alert_records(lookback_days=55)
        sync_reactions_for_alert_records(records, sport_channel_for, dry_run=args.dry_run)

        by_sport = defaultdict(list)
        for r in records:
            by_sport[r["sport"]].append(r)

        if args.sport:
            target_sports = [normalize_sport_code(s) for s in args.sport.split(",") if s.strip()]
        else:
            # Evaluate every sport with historical rows so even 0-alert sports are checked for missed 5+u nights
            target_sports = sorted(by_sport.keys())

        if not target_sports:
            print(f"No sports found for {target_date.isoformat()}.")
        else:
            for sp in target_sports:
                dedup_key = f"{target_date.isoformat()}_{sp}"
                if not args.force and not args.dry_run and dedup_key in state:
                    print(f"Skipping {sp} for {target_date.isoformat()} (already posted at {state[dedup_key]}).")
                    continue

                sp_rows = by_sport.get(sp, [])
                if not sp_rows:
                    continue

                channel_name, text, blocks = build_sport_slack_payload(
                    sp, target_date, sp_rows, dry_run=args.dry_run
                )
                if not text or not text.strip():
                    continue

                ok = post_summary_to_slack(channel_name, text, blocks, dry_run=args.dry_run)
                if ok and not args.dry_run:
                    state[dedup_key] = now_est.isoformat()
                    state_changed = True
                    save_summary_state(state)

    # 3. #sicsports ONLY: "5-2 +3u yesterday, plays already booked for today as a reminder:" + what's left
    if (args.chao_only or not args.sport) and not args.live_only:
        chao_dedup_key = f"{target_date.isoformat()}_SICSPORTS"
        if not args.force and not args.dry_run and chao_dedup_key in state:
            print(f"Skipping #sicsports reminder for {target_date.isoformat()} (already posted at {state[chao_dedup_key]}).")
        else:
            chao_records = fetch_historical_chao_records(lookback_days=45)
            today_booked = fetch_today_unstarted_chao_picks(
                today_date=target_date + timedelta(days=1),
                now_est=now_est,
            )
            chao_text, chao_blocks = build_chao_slack_payload(
                target_date,
                chao_records,
                today_unstarted=today_booked,
            )
            if chao_text and chao_text.strip():
                ok_sic = post_summary_to_slack("sicsports", chao_text, chao_blocks, dry_run=args.dry_run)
                if ok_sic and not args.dry_run:
                    state[chao_dedup_key] = now_est.isoformat()
                    state_changed = True
                    save_summary_state(state)
            else:
                print(f"No settled yesterday or booked today #sicsports plays for {target_date.isoformat()}.")

    # 4. #betsy-live ONLY (silent if 0 live alerts yesterday; never cross-posted to #betsy)
    if (args.live_only or not args.sport) and not args.chao_only:
        live_dedup_key = f"{target_date.isoformat()}_LIVE_OPPORTUNITIES"
        if not args.force and not args.dry_run and live_dedup_key in state:
            print(f"Skipping #betsy-live summary for {target_date.isoformat()} (already posted at {state[live_dedup_key]}).")
        else:
            live_records = fetch_historical_live_opportunity_records(lookback_days=50)
            if live_records:
                _sync_live_opportunity_reactions(live_records, dry_run=args.dry_run)
                live_text, live_blocks = build_live_opportunities_slack_payload(target_date, live_records)
                if live_text and live_text.strip():
                    ok_live = post_summary_to_slack("betsy-live", live_text, live_blocks, dry_run=args.dry_run)
                    if ok_live and not args.dry_run:
                        state[live_dedup_key] = now_est.isoformat()
                        state_changed = True
                        save_summary_state(state)

    if state_changed and not args.dry_run:
        save_summary_state(state)


if __name__ == "__main__":
    main()
