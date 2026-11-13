import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import requests
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from thefuzz import fuzz

from .analysis import create_snapshot
from .models import GameAnalysisSnapshot
from .slack_alerts import post_second_half_alert


REPO_DIR = Path(__file__).resolve().parents[2]
GEMINI_URL = "https://gemini.google.com/app"
ADVISORY_LOCK_ID = 864209731
DEFAULT_PROFILE_SPEC = (
    "Joe=127.0.0.1:9225:1,"
    "Joey=127.0.0.1:9223:1,"
    "Joseph=127.0.0.1:9224:2"
)
PENDING_RESPONSE_MARKERS = (
    "check back in a bit",
    "check back later",
    "generating your response",
    "responses with deep think can take some time",
)
OPTICODDS_BASE_URL = "https://api.opticodds.com/api/v3"
OPTICODDS_SPORT_MAP = {
    "NFL": ("football", "nfl"),
    "CFB": ("football", "ncaaf"),
    "NCAAF": ("football", "ncaaf"),
    "NCAAFB": ("football", "ncaaf"),
    "NBA": ("basketball", "nba"),
}
DEFAULT_OPTICODDS_SPORTSBOOKS = (
    "DraftKings",
    "FanDuel",
    "BetMGM",
    "Caesars",
    "ESPN BET",
)


@dataclass(frozen=True)
class GameCandidate:
    sports_data_id: int
    sport: str
    away_team: str
    home_team: str
    game_start: object
    away_score: object = None
    home_score: object = None
    dk_id: str = ""
    status: str = ""
    status_updated_at: object = None


@dataclass
class ActiveQuery:
    candidate: GameCandidate
    snapshot_id: object
    profile: object
    window_handle: str
    baseline_response_count: int
    submitted_monotonic: float
    next_poll_monotonic: float
    chat_url: str = ""
    consecutive_errors: int = 0


def load_environment():
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    for filename in (".env", ".env.local", "env.txt"):
        load_dotenv(REPO_DIR / filename, override=False)


def is_deep_think_halftime_enabled() -> bool:
    load_environment()
    # Google Deep Think browser automation is disabled by default.
    # Must explicitly set ENABLE_GOOGLE_DEEP_THINK=1 to enable it.
    return os.getenv("ENABLE_GOOGLE_DEEP_THINK", "0").strip().lower() in ("1", "true", "yes")



def _payload_items(payload):
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    data = payload.get("data", [])
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("fixtures", "items", "results"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def _opticodds_sportsbooks():
    raw = os.environ.get("OPTICODDS_SPORTSBOOKS", "")
    requested = [item.strip() for item in raw.split(",") if item.strip()]
    return tuple(requested or DEFAULT_OPTICODDS_SPORTSBOOKS)[:5]


def _opticodds_get(session, path, api_key, params):
    response = session.get(
        f"{os.environ.get('OPTICODDS_BASE_URL', OPTICODDS_BASE_URL).rstrip('/')}{path}",
        headers={"X-Api-Key": api_key},
        params=params,
        timeout=12,
    )
    response.raise_for_status()
    return response.json()


def _fixture_team_name(fixture, side):
    display = fixture.get(f"{side}_team_display")
    if display:
        return str(display)
    competitors = fixture.get(f"{side}_competitors") or []
    if competitors and isinstance(competitors[0], dict):
        return str(competitors[0].get("name") or competitors[0].get("abbreviation") or "")
    team = fixture.get(f"{side}_team")
    if isinstance(team, dict):
        return str(team.get("name") or team.get("display_name") or "")
    return str(team or "")


def _parse_fixture_datetime(value):
    if not value:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


def _fixture_match_score(candidate, fixture):
    away = fuzz.token_set_ratio(candidate.away_team, _fixture_team_name(fixture, "away"))
    home = fuzz.token_set_ratio(candidate.home_team, _fixture_team_name(fixture, "home"))
    if away < 55 or home < 55:
        return -1
    score = away + home
    fixture_start = _parse_fixture_datetime(fixture.get("start_date"))
    game_start = _parse_fixture_datetime(candidate.game_start)
    if not fixture_start or not game_start:
        return -1
    fixture_start, game_start = _normalize_pair(fixture_start, game_start)
    minutes_apart = abs((fixture_start - game_start).total_seconds()) / 60
    if minutes_apart > 15:
        return -1
    score -= minutes_apart / 3
    return score


def find_opticodds_fixture(candidate, fixtures):
    ranked = sorted(
        ((_fixture_match_score(candidate, fixture), fixture) for fixture in fixtures),
        key=lambda item: item[0],
        reverse=True,
    )
    return ranked[0][1] if ranked and ranked[0][0] >= 120 else None


def discover_second_half_markets(payload):
    discovered = []
    for market in _payload_items(payload):
        if not isinstance(market, dict):
            continue
        market_id = str(market.get("id") or "").strip()
        label = f"{market_id} {market.get('name') or ''}".lower().replace("_", " ")
        is_second_half = "2nd half" in label or "second half" in label
        is_target = any(term in label for term in ("moneyline", "point spread", "total points"))
        if market_id and is_second_half and is_target and market_id not in discovered:
            discovered.append(market_id)
    return discovered


def _normalized_odds(payload, market_ids):
    lines = []
    for fixture in _payload_items(payload):
        if not isinstance(fixture, dict):
            continue
        odds = fixture.get("odds") if isinstance(fixture.get("odds"), list) else []
        for odd in odds:
            if not isinstance(odd, dict) or odd.get("market_id") not in market_ids:
                continue
            lines.append(
                {
                    "sportsbook": odd.get("sportsbook"),
                    "market_id": odd.get("market_id"),
                    "market": odd.get("market"),
                    "selection": odd.get("selection") or odd.get("name"),
                    "points": odd.get("points"),
                    "price": odd.get("price"),
                    "timestamp": odd.get("timestamp"),
                }
            )
    return lines


def opticodds_fixture_status(status):
    normalized = str(status or "").strip().lower()
    if normalized == "half":
        return "halftime"
    if normalized in ("live", "inprogress", "in_progress"):
        return "inprogress"
    if normalized in ("completed", "finished"):
        return "finished"
    return normalized


def _fixture_params(candidate):
    sport, league = OPTICODDS_SPORT_MAP[candidate.sport]
    now = timezone.now()
    return [
        ("sport", sport),
        ("league", league),
        ("is_live", "true"),
        ("start_date_after", (now - timedelta(hours=4)).isoformat()),
        ("start_date_before", (now + timedelta(minutes=15)).isoformat()),
    ]


def fetch_opticodds_context(candidate, session=None, api_key=None, fixtures=None):
    api_key = api_key or os.environ.get("OPTICODDS_API_KEY", "")
    if not api_key:
        return {
            "status": "missing_api_key",
            "fixture_id": None,
            "message": "2H odds unavailable: OPTICODDS_API_KEY is not configured.",
        }
    if candidate.sport not in OPTICODDS_SPORT_MAP:
        return {
            "status": "unsupported_sport",
            "fixture_id": None,
            "message": f"Unsupported sport {candidate.sport}.",
        }

    session = session or requests.Session()
    sportsbooks = _opticodds_sportsbooks()
    fixture_id = None
    try:
        if fixtures is None:
            fixtures = _payload_items(
                _opticodds_get(session, "/fixtures", api_key, _fixture_params(candidate))
            )
        fixture = find_opticodds_fixture(candidate, fixtures)
        if fixture is None:
            return {
                "status": "fixture_not_found",
                "fixture_id": None,
                "message": "2H odds unavailable: the matching OpticOdds fixture was not found.",
            }

        fixture_id = fixture.get("id")
        fixture_status = str(fixture.get("status") or "")
        common_params = [("fixture_id", fixture_id)] + [
            ("sportsbook", sportsbook) for sportsbook in sportsbooks
        ]
        markets_payload = _opticodds_get(
            session,
            "/markets/active",
            api_key,
            common_params,
        )
        market_ids = discover_second_half_markets(markets_payload)
        base_context = {
            "fixture_id": fixture_id,
            "fixture_status": fixture_status,
            "normalized_fixture_status": opticodds_fixture_status(fixture_status),
            "sportsbooks": list(sportsbooks),
            "market_ids": market_ids,
        }
        if not market_ids:
            return {
                **base_context,
                "status": "markets_not_live",
                "message": "2H odds unavailable: OpticOdds does not currently list the target 2H markets.",
            }

        odds_params = common_params + [("market", market_id) for market_id in market_ids]
        odds_params.extend((("is_main", "true"), ("odds_format", "AMERICAN")))
        odds_payload = _opticodds_get(
            session,
            "/fixtures/odds",
            api_key,
            odds_params,
        )
        lines = _normalized_odds(odds_payload, set(market_ids))
        if not lines:
            return {
                **base_context,
                "status": "markets_not_live",
                "message": "2H odds unavailable: the discovered markets have no live main lines.",
            }
        return {**base_context, "status": "ready", "odds": lines}
    except Exception as exc:
        return {
            "status": "error",
            "fixture_id": fixture_id,
            "message": f"2H odds unavailable: OpticOdds request failed: {type(exc).__name__}: {exc}"[:1000],
        }


def render_opticodds_prompt_context(context):
    context = context or {}
    if context.get("status") != "ready":
        detail = context.get("message") or "OpticOdds 2H markets were not available."
        return (
            "\n\nCURRENT 2H ODDS: "
            f"{detail} Web-source the current 2H point spread, total, and moneyline, "
            "and label the source and observation time. Do not substitute pregame lines for "
            "current 2H prices.\n"
        )

    rendered = []
    for odd in context.get("odds", [])[:30]:
        points = "" if odd.get("points") is None else f" {odd['points']:+g}"
        price = "" if odd.get("price") is None else f" ({odd['price']:+g})"
        rendered.append(
            f"- {odd.get('sportsbook') or 'Sportsbook'} | "
            f"{odd.get('market') or odd.get('market_id')} | "
            f"{odd.get('selection') or 'selection'}{points}{price}"
        )
    return "\n\nCURRENT OPTICODDS 2H LINES (live, not pregame):\n" + "\n".join(rendered) + "\n"


PREGAME_CONTEXT_FIELDS = (
    "close_spread_pk", "line_spread_dk", "close_total_pk", "line_total_dk",
    "close_ml_pk", "line_moneyline_dk", "total_wagered_pk", "num_bets_pk",
    "lm_spread_change_pk", "lm_total_change_pk", "lm_ml_change_pk",
    "tickets_dk", "cash_dk", "tickets_dk_ml", "cash_dk_ml", "tickets_dk_t",
    "cash_dk_t", "tickets_circa", "cash_circa", "tickets_circa_ml", "cash_circa_ml",
    "tickets_circa_t", "cash_circa_t", "tickets_pk", "cash_pk", "tickets_pk_ml",
    "cash_pk_ml", "tickets_pk_t", "cash_pk_t", "tickets_sbd", "cash_sbd",
    "tickets_sbd_ml", "cash_sbd_ml", "tickets_sbd_t", "cash_sbd_t",
)


def render_pregame_prompt_context(snapshot):
    raw_data = snapshot.raw_data if isinstance(snapshot.raw_data, dict) else {}
    database = raw_data.get("database") if isinstance(raw_data.get("database"), dict) else {}
    values = [
        f"- {field}: {database[field]}"
        for field in PREGAME_CONTEXT_FIELDS
        if database.get(field) not in (None, "")
    ]
    if not values:
        values.append("- No stored split, volume, or closing-line fields were available.")

    ai_summary = re.sub(
        r"\n*2H Deep Think:[\s\S]*$", "", (snapshot.ai_summary or "").strip()
    )
    summary_section = (
        f"\nSAVED PREGAME AI HANDICAP:\n{ai_summary[:3000]}"
        if ai_summary
        else "\nSAVED PREGAME AI HANDICAP: None was run for this game."
    )
    return (
        "\n\nPREGAME MARKET SNAPSHOT (not current 2H pricing):\n"
        + "\n".join(values)
        + summary_section
        + "\nUse these pregame splits and volume to identify any sharp spread, moneyline, or "
        "total lean. Note whether the pregame handicap expected a slow start or expressed "
        "consensus on 1H, 2H, or live derivatives, and whether current play plus current 2H "
        "prices confirm or invalidate the initial market lean and AI handicap.\n"
    )


def calculate_imputed_second_half_baselines(candidate, snapshot=None):
    """
    Computes mathematical 2H baseline benchmarks from pregame closing
    lines and 1H score to provide an objective reference for Deep Think.
    """
    raw_data = getattr(snapshot, "raw_data", None) if snapshot else {}
    database = raw_data.get("database") if isinstance(raw_data, dict) and isinstance(raw_data.get("database"), dict) else {}

    pregame_spread = None
    for field in ("close_spread_pk", "line_spread_dk"):
        val = database.get(field)
        if val is not None and str(val).strip() not in ("", "None", "nan"):
            try:
                pregame_spread = float(val)
                break
            except (ValueError, TypeError):
                pass

    pregame_total = None
    for field in ("close_total_pk", "line_total_dk"):
        val = database.get(field)
        if val is not None and str(val).strip() not in ("", "None", "nan"):
            try:
                pregame_total = float(val)
                break
            except (ValueError, TypeError):
                pass

    pregame_ml = None
    for field in ("close_ml_pk", "line_moneyline_dk"):
        val = database.get(field)
        if val is not None and str(val).strip() not in ("", "None", "nan"):
            try:
                pregame_ml = float(val)
                break
            except (ValueError, TypeError):
                pass

    away_score = candidate.away_score if candidate.away_score is not None else None
    home_score = candidate.home_score if candidate.home_score is not None else None

    lines = []
    lines.append(f"• Teams: {candidate.away_team} @ {candidate.home_team} ({candidate.sport})")
    first_half_total = None
    first_half_diff = None
    if away_score is not None and home_score is not None:
        try:
            away_score_num = float(away_score)
            home_score_num = float(home_score)
            first_half_total = away_score_num + home_score_num
            first_half_diff = home_score_num - away_score_num
            lines.append(
                f"• 1H Score: {candidate.away_team} {away_score_num:g}, {candidate.home_team} {home_score_num:g} "
                f"(1H Total: {first_half_total:g} pts, 1H Margin: {candidate.home_team} {first_half_diff:+g})"
            )
        except (ValueError, TypeError):
            lines.append(f"• 1H Score: {candidate.away_team} {away_score}, {candidate.home_team} {home_score}")
    else:
        lines.append("• 1H Score: Halftime pending / live in-progress")

    if pregame_total is not None:
        lines.append(f"• Pregame Closing Total: {pregame_total:g}")
        imputed_2h_total = round(pregame_total * 0.50, 1)
        lines.append(f"• Imputed 2H Total Baseline: ~{imputed_2h_total:g} pts")
        if first_half_total is not None:
            imputed_live_total = round(first_half_total + imputed_2h_total, 1)
            pace_diff = round(first_half_total - (pregame_total * 0.50), 1)
            pace_label = "above pregame pace" if pace_diff > 0 else "below pregame pace" if pace_diff < 0 else "on pace"
            lines.append(f"• Imputed Live Game Total Benchmark: ~{imputed_live_total:g} pts (1H was {abs(pace_diff):g} pts {pace_label})")
    else:
        lines.append("• Pregame Closing Total: Not recorded in pregame snapshot")

    if pregame_spread is not None:
        lines.append(f"• Pregame Closing Spread: {candidate.home_team} {pregame_spread:+g}")
        imputed_2h_spread = round(pregame_spread * 0.50, 1)
        lines.append(f"• Imputed 2H Spread Baseline: {candidate.home_team} {imputed_2h_spread:+g}")
        if first_half_diff is not None:
            imputed_live_spread = round(first_half_diff + imputed_2h_spread, 1)
            lines.append(f"• Imputed Live Game Spread Benchmark: {candidate.home_team} {imputed_live_spread:+g}")
    else:
        lines.append("• Pregame Closing Spread: Not recorded in pregame snapshot")

    if pregame_ml is not None:
        lines.append(f"• Pregame Closing Moneyline: {candidate.home_team} {pregame_ml:+g}")

    return "\n".join(lines)


def build_prompt(
    candidate,
    in_progress=False,
    opticodds_context=None,
    pregame_context="",
    snapshot=None,
):
    state = "IN-PROGRESS LIVE" if in_progress else "HALFTIME"
    score = ""
    if candidate.away_score is not None and candidate.home_score is not None:
        score = (
            f" Current score at {state}: {candidate.away_team} {candidate.away_score}, "
            f"{candidate.home_team} {candidate.home_score}."
        )

    imputed_baselines = calculate_imputed_second_half_baselines(candidate, snapshot)
    market_context = render_opticodds_prompt_context(opticodds_context) if opticodds_context else ""

    return (
        f"{candidate.away_team} vs {candidate.home_team}: handicap the 1H and predict the 2H.\n"
        f"This is a {state} analysis.{score}\n\n"
        f"IMPUTED BASELINES & 1H PERFORMANCE:\n{imputed_baselines}\n"
        f"{pregame_context}{market_context}\n"
        "TASK: Conduct an unsupervised predictive analysis of the second half.\n"
        "Do NOT search the web for live lines. Instead, use your deep sports modeling capabilities, "
        "the 1H box score, pace, statistical variance, and pregame indicators to predict 2H performance and find "
        "subtle, unpriced value.\n\n"
        "Key Areas of Investigation:\n"
        "1. 1H Statistical Reality vs Flukes: Examine yards per play, third-down rates, red zone efficiency, "
        "turnover luck, and defensive scores. Determine which team's 1H performance is sustainable vs fluky.\n"
        "2. Coaching Adjustments & Tempo: Evaluate each head coach and coordinator's historical second-half "
        "adjustments. Does the trailing team dramatically increase offensive tempo? Does the leading coach become "
        "overly conservative, running into heavy boxes and bleeding clock?\n"
        "3. Conditioning & Depth: Factor in weather, heat/humidity, altitude, trench fatigue, and depth disparity.\n"
        "4. Actionable Value Thresholds: Formulate specific value lines that represent positive expected value (+EV):\n"
        "   - 2H Total target: e.g. 'Take 2H Under 21.5 (-110) or higher' (or 2H Over at X or lower)\n"
        "   - 2H / Live Spread target: e.g. 'Take [Team] 2H Spread at +3.5 (-110) or better'\n"
        "   - 2H / Live Moneyline target: e.g. 'Take [Team] ML at +200 or better'\n"
        "5. Confidence Scale (0 to 10): Rate your overall confidence on a sliding scale from 0 to 10 based on "
        "the clarity of the data and how subtle the factor is such that oddsmakers likely have not adjusted for it.\n\n"
        "REQUIRED OUTPUT SECTIONS:\n"
        "• Best 2H Bet: [Single prioritized recommendation with exact target threshold line and odds]\n"
        "• Confidence: [0-10 Rating]/10 - [One concise sentence explaining the unpriced edge]\n"
        "• Projected 2H Score: [Away Score] - [Home Score] (Projected Final: [Away Score] - [Home Score])\n"
        "• Key Tactical & Coaching Factor: [Primary 2H schematic or tempo adjustment]\n"
        "• Primary Risk: [Main script risk or volatility factor]\n"
        "Clearly state the best 2H bet, a projected 2H score, a projected final score, and the main risks. Do not use Deep Research."
    )


def poll_interval_seconds(elapsed_seconds):
    if elapsed_seconds < 180:
        return 180 - elapsed_seconds
    if elapsed_seconds < 600:
        return 60
    if elapsed_seconds < 900:
        return 30
    return 60


def is_pending_response(analysis_text):
    normalized = re.sub(r"\s+", " ", analysis_text or "").strip().lower()
    return not normalized or any(marker in normalized for marker in PENDING_RESPONSE_MARKERS)


def fallback_summary(analysis_text, max_chars=1000):
    lines = [re.sub(r"\s+", " ", line).strip(" -*•\t") for line in analysis_text.splitlines()]
    useful = []
    terms = (
        "best", "confidence", "2h", "second half", "spread", "moneyline", "total", "under", "over",
        "prediction", "projected", "lean", "prop", "risk", "take",
    )
    for line in lines:
        if len(line) < 10 or not any(term in line.lower() for term in terms):
            continue
        rendered = f"• {line}"
        if rendered not in useful:
            useful.append(rendered)
        if len("\n".join(useful)) >= max_chars or len(useful) >= 5:
            break
    if not useful:
        compact = re.sub(r"\s+", " ", analysis_text).strip()
        return compact[:max_chars]
    return "\n".join(useful)[:max_chars]


def summarize_with_agy(analysis_text, matchup):
    agy = shutil.which("agy") or os.path.expanduser("~/.local/bin/agy")
    if not os.path.isfile(agy):
        return fallback_summary(analysis_text)

    prompt = (
        f"Summarize this Gemini Deep Think 2H analysis for {matchup} into 3-5 concise "
        "Slack-ready bullets. Format as follows:\n"
        "• Best 2H Bet: [Exact pick with target threshold & odds, e.g., 'Take 2H Under 21.5 (-110) or higher']\n"
        "• Confidence: [X/10] - [1-sentence rationale on the subtle/unpriced edge]\n"
        "• Projected 2H Score: [Score] (Projected Final: [Score])\n"
        "• Key Risk: [Primary game script risk or dependency]\n"
        "Preserve exact lines and confidence ratings. Return only the bullets.\n\n" + analysis_text
    )
    for model_args in (
        ["--model=gemini-4-carbon", "--effort=low"],
        ["--model=gemini-4-argon-high"],
    ):
        try:
            result = subprocess.run(
                [
                    agy,
                    "--print",
                    prompt,
                    *model_args,
                    "--mode=plan",
                    "--sandbox",
                    "--print-timeout=1m",
                ],
                cwd=REPO_DIR,
                capture_output=True,
                text=True,
                timeout=70,
            )
            summary = (result.stdout or "").strip()
            if result.returncode == 0 and summary:
                return summary[:1800]
        except Exception as exc:
            print(f"[2h-deep-think] agy summary fallback ({model_args[0]}): {type(exc).__name__}: {exc}")
    return fallback_summary(analysis_text)


def merge_summary(existing, second_half):
    second_half = (second_half or "").strip()
    existing = (existing or "").strip()
    if not second_half:
        return existing
    section = f"2H Deep Think:\n{second_half}"
    if not existing:
        return section
    if "2H Deep Think:" in existing:
        return re.sub(r"\n*2H Deep Think:[\s\S]*$", f"\n\n{section}", existing).strip()
    return f"{existing}\n\n{section}"


def _dict_rows(cursor):
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def candidate_from_row(row):
    return GameCandidate(
        sports_data_id=row["id"],
        sport=(row.get("sport") or "").upper(),
        away_team=row.get("away_team") or "Away",
        home_team=row.get("home_team") or "Home",
        game_start=row.get("date"),
        away_score=row.get("away_score"),
        home_score=row.get("home_score"),
        dk_id=row.get("dk_id") or "",
        status=(row.get("status") or "").lower(),
        status_updated_at=row.get("status_updated_at"),
    )


def fetch_candidates(game_id=None, allow_in_progress=False):
    params = []
    if game_id is not None:
        where = "d.id = %s"
        params.append(game_id)
        if allow_in_progress:
            where += (
                " AND LOWER(COALESCE(d.status, '')) IN "
                "('inprogress', 'in_progress', 'live') AND d.is_final IS NOT TRUE"
            )
        else:
            where += " AND LOWER(COALESCE(d.status, '')) = 'halftime'"
        snapshot_filter = """
            AND NOT EXISTS (
                SELECT 1
                FROM sports_gameanalysissnapshot s
                WHERE s.sports_data_id = d.id
                  AND s.second_half_deep_think_text IS NOT NULL
            )
        """
    else:
        where = """
            UPPER(d.sport) IN ('NFL', 'NBA', 'CFB', 'NCAAF', 'NCAAFB')
            AND LOWER(COALESCE(d.status, '')) = 'halftime'
            AND d.date BETWEEN NOW() - INTERVAL '6 hours' AND NOW() + INTERVAL '5 minutes'
            AND d.is_final IS NOT TRUE
        """
        snapshot_filter = """
            AND NOT EXISTS (
                SELECT 1
                FROM sports_gameanalysissnapshot s
                WHERE s.sports_data_id = d.id
                  AND (
                      s.second_half_deep_think_text IS NOT NULL
                      OR s.second_half_deep_think_status IN ('running', 'complete', 'completed')
                      OR (
                          s.second_half_deep_think_status = 'failed'
                          AND s.second_half_deep_think_completed_at > NOW() - INTERVAL '45 minutes'
                      )
                  )
            )
        """

    with connection.cursor() as cursor:
        cursor.execute(
            f"""
                SELECT d.id, d.sport, d.away_team, d.home_team, d.date,
                       d.away_score, d.home_score, d.dk_id, d.status, d.status_updated_at
                FROM sports.data d
                WHERE {where}
                  {snapshot_filter}
                ORDER BY COALESCE(d.status_updated_at, d.modified_at), d.date, d.id
            """,
            params,
        )
        raw_candidates = [candidate_from_row(row) for row in _dict_rows(cursor)]

    deduped = []
    seen_matchups = []
    for cand in raw_candidates:
        date_key = cand.game_start.date() if cand.game_start else None
        away = cand.away_team.strip()
        home = cand.home_team.strip()
        is_dupe = False
        for seen_sport, seen_away, seen_home, seen_date in seen_matchups:
            if seen_sport == cand.sport and seen_date == date_key:
                if (
                    fuzz.token_set_ratio(away, seen_away) >= 70
                    and fuzz.token_set_ratio(home, seen_home) >= 70
                ):
                    is_dupe = True
                    break
        if not is_dupe:
            seen_matchups.append((cand.sport, away, home, date_key))
            deduped.append(cand)
    return deduped


def fetch_current_game(sports_data_id):
    with connection.cursor() as cursor:
        cursor.execute(
            """
                SELECT id, sport, away_team, home_team, date, away_score, home_score,
                       dk_id, status, status_updated_at
                FROM sports.data WHERE id = %s
            """,
            [sports_data_id],
        )
        rows = _dict_rows(cursor)
    return rows[0] if rows else None


class CandidateClaimUnavailable(Exception):
    pass


def _mark_candidate_processing(candidate):
    if candidate.status != "halftime":
        return
    with connection.cursor() as cursor:
        cursor.execute(
            """
                UPDATE sports.data
                SET status = 'processing_deep_think', status_updated_at = NOW()
                WHERE id = %s
                  AND LOWER(COALESCE(status, '')) = 'halftime'
                  AND is_final IS NOT TRUE
                RETURNING id
            """,
            [candidate.sports_data_id],
        )
        if cursor.fetchone() is None:
            raise CandidateClaimUnavailable


def claim_candidate(candidate, profile_label):
    stale_before = timezone.now() - timedelta(minutes=60)
    try:
        with transaction.atomic():
            _mark_candidate_processing(candidate)
            designated = (
                GameAnalysisSnapshot.objects.select_for_update()
                .filter(
                    sports_data_id=candidate.sports_data_id,
                    second_half_deep_think_status__isnull=False,
                )
                .order_by("-created_at")
                .first()
            )
            if designated:
                if designated.second_half_deep_think_text:
                    raise CandidateClaimUnavailable
                if (
                    designated.second_half_deep_think_status
                    == GameAnalysisSnapshot.SECOND_HALF_STATUS_RUNNING
                    and designated.second_half_deep_think_started_at
                    and designated.second_half_deep_think_started_at > stale_before
                ):
                    raise CandidateClaimUnavailable
                snapshot = designated
            else:
                snapshot = (
                    GameAnalysisSnapshot.objects.select_for_update()
                    .filter(sports_data_id=candidate.sports_data_id)
                    .order_by("-created_at")
                    .first()
                )
                if snapshot is None:
                    snapshot = create_snapshot(candidate.sports_data_id, "spread", "pass")
                    snapshot.selection_text = (
                        f"{candidate.away_team} @ {candidate.home_team} - Second-half Deep Think"
                    )

            now = timezone.now()
            snapshot.second_half_deep_think_status = GameAnalysisSnapshot.SECOND_HALF_STATUS_RUNNING
            snapshot.second_half_deep_think_error = ""
            snapshot.second_half_deep_think_profile = profile_label
            snapshot.second_half_deep_think_started_at = now
            snapshot.second_half_deep_think_detected_at = candidate.status_updated_at or now
            snapshot.second_half_deep_think_completed_at = None
            snapshot.second_half_deep_think_chat_url = ""
            snapshot.second_half_deep_think_slack_ts = ""
            snapshot.second_half_deep_think_slack_skipped_at = None
            snapshot.save(
                update_fields=[
                    "selection_text",
                    "second_half_deep_think_status",
                    "second_half_deep_think_error",
                    "second_half_deep_think_profile",
                    "second_half_deep_think_started_at",
                    "second_half_deep_think_detected_at",
                    "second_half_deep_think_completed_at",
                    "second_half_deep_think_chat_url",
                    "second_half_deep_think_slack_ts",
                    "second_half_deep_think_slack_skipped_at",
                ]
            )
            return snapshot
    except (CandidateClaimUnavailable, IntegrityError):
        return None


def record_chat_url(snapshot_id, chat_url):
    if chat_url:
        GameAnalysisSnapshot.objects.filter(pk=snapshot_id).update(
            second_half_deep_think_chat_url=chat_url[:500]
        )


def record_opticodds_context(snapshot_id, context):
    with transaction.atomic():
        snapshot = GameAnalysisSnapshot.objects.select_for_update().get(pk=snapshot_id)
        raw_data = dict(snapshot.raw_data or {})
        second_half = dict(raw_data.get("second_half_deep_think") or {})
        second_half["opticodds"] = context
        raw_data["second_half_deep_think"] = second_half
        snapshot.raw_data = raw_data
        snapshot.optic_fixture_id = context.get("fixture_id") or None
        snapshot.save(update_fields=["raw_data", "optic_fixture_id"])
        return snapshot


def record_failure(snapshot_id, error):
    with transaction.atomic():
        snapshot = GameAnalysisSnapshot.objects.select_for_update().get(pk=snapshot_id)
        snapshot.second_half_deep_think_status = GameAnalysisSnapshot.SECOND_HALF_STATUS_FAILED
        snapshot.second_half_deep_think_error = str(error)[:4000]
        snapshot.second_half_deep_think_completed_at = timezone.now()
        snapshot.save(
            update_fields=[
                "second_half_deep_think_status",
                "second_half_deep_think_error",
                "second_half_deep_think_completed_at",
            ]
        )
        with connection.cursor() as cursor:
            cursor.execute(
                """
                    UPDATE sports.data
                    SET status = 'deep_think_failed', status_updated_at = NOW()
                    WHERE id = %s
                      AND LOWER(COALESCE(status, '')) = 'processing_deep_think'
                      AND is_final IS NOT TRUE
                """,
                [snapshot.sports_data_id],
            )


def record_completion(snapshot_id, analysis_text, chat_url):
    snapshot = GameAnalysisSnapshot.objects.get(pk=snapshot_id)
    game = snapshot.raw_data.get("game") or {}
    matchup = f"{game.get('away_team', 'Away')} @ {game.get('home_team', 'Home')}"
    fallback = fallback_summary(analysis_text)
    snapshot.second_half_deep_think_text = analysis_text
    snapshot.second_half_deep_think_status = GameAnalysisSnapshot.SECOND_HALF_STATUS_COMPLETE
    snapshot.second_half_deep_think_error = ""
    snapshot.second_half_deep_think_completed_at = timezone.now()
    snapshot.second_half_deep_think_chat_url = (chat_url or "")[:500]
    snapshot.ai_summary = merge_summary(snapshot.ai_summary, fallback)
    snapshot.save(
        update_fields=[
            "second_half_deep_think_text",
            "second_half_deep_think_status",
            "second_half_deep_think_error",
            "second_half_deep_think_completed_at",
            "second_half_deep_think_chat_url",
            "ai_summary",
        ]
    )
    summary = summarize_with_agy(analysis_text, matchup)
    if summary != fallback:
        snapshot.ai_summary = merge_summary(snapshot.ai_summary, summary)
        snapshot.save(update_fields=["ai_summary"])
    return snapshot


def _normalize_pair(left, right):
    if left is None or right is None:
        return left, right
    if timezone.is_aware(left) and timezone.is_naive(right):
        right = timezone.make_aware(right, left.tzinfo)
    elif timezone.is_naive(left) and timezone.is_aware(right):
        left = timezone.make_aware(left, right.tzinfo)
    return left, right


def slack_deadline_passed(snapshot, now=None):
    now = now or timezone.now()
    detected = getattr(snapshot, "second_half_deep_think_detected_at", None) or getattr(snapshot, "second_half_deep_think_started_at", None)
    detected, now = _normalize_pair(detected, now)
    return bool(detected and now > detected + timedelta(minutes=15))


def post_ready_slack(no_slack=False, sports_data_id=None):
    queryset = GameAnalysisSnapshot.objects.filter(
        second_half_deep_think_status__in=[
            GameAnalysisSnapshot.SECOND_HALF_STATUS_COMPLETE,
            GameAnalysisSnapshot.SECOND_HALF_STATUS_FAILED,
        ],
        second_half_deep_think_slack_ts="",
        second_half_deep_think_slack_skipped_at__isnull=True,
    )
    if sports_data_id is not None:
        queryset = queryset.filter(sports_data_id=sports_data_id)
    snapshots = list(queryset.order_by("second_half_deep_think_completed_at"))
    for snapshot in snapshots:
        if no_slack:
            snapshot.second_half_deep_think_slack_skipped_at = timezone.now()
            snapshot.save(update_fields=["second_half_deep_think_slack_skipped_at"])
            print(f"[2h-deep-think] Slack disabled for {snapshot.sports_data_id}; marked skipped.")
            continue
        game = fetch_current_game(snapshot.sports_data_id)
        if not game:
            continue
        try:
            ts = post_second_half_alert(snapshot, game)
            snapshot.second_half_deep_think_slack_ts = str(ts)
            snapshot.save(update_fields=["second_half_deep_think_slack_ts"])
            print(f"[2h-deep-think] Posted {snapshot.sports_data_id} to Slack at {ts}.")
        except Exception as exc:
            print(f"[2h-deep-think] Slack retry pending for {snapshot.sports_data_id}: {exc}")


def _espn_events(cache):
    seen = set()
    for candidates in cache.values():
        for event in candidates:
            marker = (
                event.get("h_name"),
                event.get("a_name"),
                event.get("dt_est"),
                event.get("status_type"),
            )
            if marker not in seen:
                seen.add(marker)
                yield event


def find_espn_status(candidate, cache):
    best = None
    best_score = -1
    game_start = _parse_fixture_datetime(candidate.game_start)
    for event in _espn_events(cache):
        event_start = _parse_fixture_datetime(event.get("dt_est"))
        if not game_start or not event_start:
            continue
        event_start, normalized_start = _normalize_pair(event_start, game_start)
        if abs((event_start - normalized_start).total_seconds()) > 15 * 60:
            continue
        home_score = fuzz.token_set_ratio(candidate.home_team, event.get("h_name") or "")
        away_score = fuzz.token_set_ratio(candidate.away_team, event.get("a_name") or "")
        score = home_score + away_score
        if home_score >= 55 and away_score >= 55 and score > best_score:
            best = event.get("status_type")
            best_score = score
    return best


def _secondary_trigger_candidates():
    with connection.cursor() as cursor:
        cursor.execute(
            """
                SELECT id, sport, away_team, home_team, date, away_score, home_score,
                       dk_id, status, status_updated_at
                FROM sports.data
                WHERE UPPER(sport) IN ('NFL', 'NBA', 'CFB', 'NCAAF', 'NCAAFB')
                  AND date BETWEEN NOW() - INTERVAL '4 hours' AND NOW() + INTERVAL '5 minutes'
                  AND is_final IS NOT TRUE
                  AND LOWER(COALESCE(status, '')) NOT IN (
                      'finished', 'completed', 'final', 'post', 'halftime',
                      'processing_deep_think'
                  )
            """
        )
        return [candidate_from_row(row) for row in _dict_rows(cursor)]


def refresh_opticodds_halftime_statuses(dry_run=False):
    api_key = os.environ.get("OPTICODDS_API_KEY", "")
    if not api_key:
        return 0

    from update_live_scores import fetch_espn_live_scores

    candidates = _secondary_trigger_candidates()
    if not candidates:
        return 0

    session = requests.Session()
    now = timezone.now()
    updated = 0
    for sport in sorted({candidate.sport for candidate in candidates}):
        sport_candidates = [candidate for candidate in candidates if candidate.sport == sport]
        espn_sport = "CFB" if sport in ("CFB", "NCAAF", "NCAAFB") else sport
        espn_cache = {}
        for target_date in sorted({candidate.game_start.date() for candidate in sport_candidates}):
            try:
                fetched = fetch_espn_live_scores(espn_sport, target_date=target_date)
                for key, events in fetched.items():
                    espn_cache.setdefault(key, []).extend(events)
            except Exception as exc:
                print(f"[2h-deep-think] ESPN secondary-trigger check failed: {exc}")

        try:
            fixtures = _payload_items(
                _opticodds_get(
                    session,
                    "/fixtures",
                    api_key,
                    _fixture_params(sport_candidates[0]),
                )
            )
        except Exception as exc:
            print(f"[2h-deep-think] OpticOdds halftime fallback warning for {sport}: {exc}")
            continue

        for candidate in sport_candidates:
            espn_status = find_espn_status(candidate, espn_cache)
            if espn_status is not None:
                # ESPN is authoritative whenever it has the same matchup and kickoff.
                continue
            fixture = find_opticodds_fixture(candidate, fixtures)
            fixture_start = _parse_fixture_datetime(fixture.get("start_date")) if fixture else None
            if not fixture or opticodds_fixture_status(fixture.get("status")) != "halftime":
                continue
            fixture_start, normalized_now = _normalize_pair(fixture_start, now)
            if not fixture_start or fixture_start < normalized_now - timedelta(hours=4):
                continue
            if dry_run:
                print(
                    f"[2h-deep-think] OpticOdds would mark {candidate.sports_data_id} halftime "
                    f"from fixture {fixture.get('id')}."
                )
                continue
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                        UPDATE sports.data
                        SET status = 'halftime', status_updated_at = NOW()
                        WHERE id = %s
                          AND is_final IS NOT TRUE
                          AND LOWER(COALESCE(status, '')) NOT IN (
                              'finished', 'completed', 'final', 'post',
                              'halftime', 'processing_deep_think'
                          )
                        RETURNING id
                    """,
                    [candidate.sports_data_id],
                )
                if cursor.fetchone():
                    updated += 1
                    print(
                        f"[2h-deep-think] OpticOdds secondary trigger marked "
                        f"{candidate.sports_data_id} halftime ({fixture.get('id')})."
                    )
    return updated


def refresh_target_statuses(dry_run=False):
    from update_live_scores import update_live_scores

    now = timezone.localtime() if timezone.is_aware(timezone.now()) else timezone.now()
    dates = [now.date()]
    if now.hour < 4:
        dates.append(now.date() - timedelta(days=1))
    for target_date in dates:
        for sport in ("NFL", "NBA", "CFB"):
            try:
                update_live_scores(
                    sport=sport,
                    target_date=target_date,
                    dry_run=dry_run,
                    only_started=True,
                )
            except Exception as exc:
                print(f"[2h-deep-think] {sport} status refresh warning: {type(exc).__name__}: {exc}")


def parse_profile_spec(raw=None):
    raw = raw or os.environ.get("GEMINI_CHROME_PROFILES", DEFAULT_PROFILE_SPEC)
    profiles = []
    for item in raw.split(","):
        item = item.strip()
        match = re.fullmatch(r"([^=]+)=([^:]+):(\d+)(?::(\d+))?", item)
        if not match:
            raise ValueError(
                "GEMINI_CHROME_PROFILES entries must look like Joe=127.0.0.1:9225:1"
            )
        label, host, port, capacity = match.groups()
        profiles.append(
            ChromeProfile(label.strip(), host, int(port), int(capacity or 1))
        )
    return profiles


class ProfileQuotaExhausted(RuntimeError):
    pass


class ChromeProfile:
    def __init__(self, label, host, port, capacity=1):
        self.label = label
        self.host = host
        self.port = port
        self.capacity = max(1, capacity)
        self.driver = None
        self.active_handles = set()
        self.quota_exhausted = False
        self.By = None
        self.Keys = None
        self.WebDriverWait = None

    @property
    def available(self):
        return (
            self.driver is not None
            and not self.quota_exhausted
            and len(self.active_handles) < self.capacity
        )

    def connect(self):
        import socket
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.5)
        try:
            res = sock.connect_ex((self.host, self.port))
            if res != 0:
                raise ConnectionRefusedError(f"Port {self.port} is not listening.")
        finally:
            sock.close()

        # Ensure at least one open 'page' exists so ChromeDriver doesn't fail with 'unable to discover open pages'
        try:
            import urllib.request
            req = urllib.request.urlopen(f"http://{self.host}:{self.port}/json/list", timeout=2)
            pages = json.loads(req.read().decode())
            page_tabs = [p for p in pages if p.get("type") == "page"]
            if not page_tabs:
                put_req = urllib.request.Request(
                    f"http://{self.host}:{self.port}/json/new?https://gemini.google.com/app",
                    data=b"",
                    method="PUT",
                )
                urllib.request.urlopen(put_req, timeout=3)
        except Exception:
            pass

        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys
        from selenium.webdriver.support.ui import WebDriverWait

        options = Options()
        options.add_experimental_option("debuggerAddress", f"{self.host}:{self.port}")
        driver_path = os.environ.get("CHROMEDRIVER_PATH")
        if driver_path:
            self.driver = webdriver.Chrome(service=Service(driver_path), options=options)
        else:
            self.driver = webdriver.Chrome(options=options)
        self.By = By
        self.Keys = Keys
        self.WebDriverWait = WebDriverWait
        return self

    def _visible(self, elements):
        return [element for element in elements if element.is_displayed()]

    def _mode_button(self):
        buttons = self.driver.find_elements(
            self.By.CSS_SELECTOR, '[data-test-id="bard-mode-menu-button"]'
        )
        if not buttons:
            buttons = self.driver.find_elements(
                self.By.CSS_SELECTOR, 'button[aria-label^="Open mode picker"]'
            )
        visible = self._visible(buttons)
        return visible[0] if visible else None

    def _mode_menu_items(self):
        return self._visible(
            self.driver.find_elements(self.By.CSS_SELECTOR, '[role="menuitem"]')
        )

    def ensure_deep_think(self):
        button = self.WebDriverWait(self.driver, 45).until(lambda _driver: self._mode_button())
        current = f"{button.text} {button.get_attribute('aria-label') or ''}"
        if "Deep Think" not in current:
            menu_items = self._mode_menu_items()
            if not menu_items:
                self.driver.execute_script("arguments[0].click();", button)
                menu_items = self.WebDriverWait(self.driver, 20).until(
                    lambda _driver: self._mode_menu_items()
                )
            all_text = " ".join(item.text for item in menu_items)
            if "Limit resets" in all_text:
                raise ProfileQuotaExhausted(
                    f"Gemini Deep Think quota reached for {self.label}: {all_text}"
                )
            target = next(
                (
                    item
                    for item in menu_items
                    if "Deep Think" in (item.text or "")
                    and "Research" not in (item.text or "")
                ),
                None,
            )
            if target is None:
                pro = next(
                    (item for item in menu_items if "3.1 Pro" in (item.text or "")),
                    None,
                )
                if pro is None:
                    raise ProfileQuotaExhausted(
                        f"Gemini 3.1 Pro / Deep Think not available for {self.label} ({all_text})"
                    )
                self.driver.execute_script("arguments[0].click();", pro)
                button = self.WebDriverWait(self.driver, 20).until(
                    lambda _driver: self._mode_button()
                )
                self.driver.execute_script("arguments[0].click();", button)
                menu_items = self.WebDriverWait(self.driver, 20).until(
                    lambda _driver: self._mode_menu_items()
                )
                target = next(
                    (
                        item
                        for item in menu_items
                        if "Deep Think" in (item.text or "")
                        and "Research" not in (item.text or "")
                    ),
                    None,
                )
            if target is None:
                raise ProfileQuotaExhausted(
                    f"Gemini Deep Think option not available for {self.label}."
                )
            self.driver.execute_script("arguments[0].click();", target)
            button = self.WebDriverWait(self.driver, 20).until(lambda _driver: self._mode_button())
        verified = f"{button.text} {button.get_attribute('aria-label') or ''}"
        if "Deep Think" not in verified:
            raise RuntimeError(f"Gemini mode verification failed: {verified!r}")

    def disable_personal_intelligence(self):
        selectors = (
            'button[aria-label="Upload & tools"]',
            'button[aria-label="Add files"]',
        )
        tools_button = None
        for selector in selectors:
            visible = self._visible(self.driver.find_elements(self.By.CSS_SELECTOR, selector))
            if visible:
                tools_button = visible[0]
                break
        if tools_button is None:
            raise RuntimeError("Gemini Upload & tools button was not found.")
        tools_button.click()
        switch = self.WebDriverWait(self.driver, 15).until(
            lambda driver: next(
                iter(self._visible(driver.find_elements(
                    self.By.CSS_SELECTOR,
                    '[role="switch"][aria-label="Personal Intelligence"]',
                ))),
                None,
            )
        )
        if (switch.get_attribute("aria-checked") or "").lower() == "true":
            switch.click()
            switch = self.WebDriverWait(self.driver, 15).until(
                lambda driver: next(
                    iter(self._visible(driver.find_elements(
                        self.By.CSS_SELECTOR,
                        '[role="switch"][aria-label="Personal Intelligence"]',
                    ))),
                    None,
                )
            )
        if (switch.get_attribute("aria-checked") or "").lower() != "false":
            raise RuntimeError("Personal Intelligence could not be verified off.")
        self.driver.find_element(self.By.TAG_NAME, "body").send_keys(self.Keys.ESCAPE)

    def submit(self, prompt):
        self.driver.switch_to.new_window("tab")
        handle = self.driver.current_window_handle
        self.active_handles.add(handle)
        try:
            self.driver.get(GEMINI_URL)
            self.ensure_deep_think()
            self.disable_personal_intelligence()
            textbox = self.WebDriverWait(self.driver, 45).until(
                lambda driver: next(
                    iter(self._visible(driver.find_elements(
                        self.By.CSS_SELECTOR,
                        '[contenteditable="true"][aria-label="Enter a prompt for Gemini"]',
                    ))),
                    None,
                )
            )
            baseline = len(self.driver.find_elements(self.By.CSS_SELECTOR, "message-content"))
            textbox.click()
            modifier = self.Keys.COMMAND if sys.platform == "darwin" else self.Keys.CONTROL
            textbox.send_keys(modifier, "a")
            textbox.send_keys(self.Keys.DELETE)
            textbox.send_keys(prompt)
            textbox.send_keys(self.Keys.RETURN)
            self.WebDriverWait(self.driver, 30).until(
                lambda driver: driver.current_url != GEMINI_URL
                or bool(driver.find_elements(self.By.CSS_SELECTOR, "model-response"))
            )
            start_url_wait = time.monotonic()
            while time.monotonic() - start_url_wait < 8:
                if self.driver.current_url != GEMINI_URL:
                    break
                time.sleep(0.5)
            return handle, baseline, self.driver.current_url
        except Exception:
            self.release(handle)
            raise

    def _response_state(self):
        busy = False
        for selector in (
            'button[aria-label*="Stop"]',
            'button[aria-label*="stop"]',
            'mat-progress-spinner',
            '[role="progressbar"]',
        ):
            if self._visible(self.driver.find_elements(self.By.CSS_SELECTOR, selector)):
                busy = True
                break
        responses = self._visible(self.driver.find_elements(self.By.CSS_SELECTOR, "message-content"))
        text = ""
        if responses:
            text = (responses[-1].get_attribute("innerText") or responses[-1].text or "").strip()
        return busy, responses, text

    def poll(self, handle, baseline_response_count):
        self.driver.switch_to.window(handle)
        chat_url = self.driver.current_url
        busy, responses, text = self._response_state()
        if len(responses) <= baseline_response_count or busy:
            return None, chat_url
        if len(text) < 80 or is_pending_response(text):
            return None, chat_url
        return text, chat_url

    def release(self, handle):
        try:
            self.driver.switch_to.window(handle)
            self.driver.close()
        except Exception:
            pass
        self.active_handles.discard(handle)

    def preflight(self):
        self.driver.switch_to.new_window("tab")
        handle = self.driver.current_window_handle
        try:
            self.driver.get(GEMINI_URL)
            self.ensure_deep_think()
            self.disable_personal_intelligence()
            return True
        finally:
            self.release(handle)


def connect_profiles(selected_label=None):
    connected = []
    for profile in parse_profile_spec():
        if selected_label and profile.label.lower() != selected_label.lower():
            continue
        try:
            profile.connect()
            connected.append(profile)
            print(
                f"[2h-deep-think] Connected Chrome profile {profile.label} "
                f"at {profile.host}:{profile.port} (capacity {profile.capacity})."
            )
        except Exception as exc:
            print(
                f"[2h-deep-think] Chrome profile {profile.label} unavailable at "
                f"{profile.host}:{profile.port}: {type(exc).__name__}: {exc}"
            )
    return connected


@contextmanager
def advisory_run_lock():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [ADVISORY_LOCK_ID])
        acquired = bool(cursor.fetchone()[0])
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [ADVISORY_LOCK_ID])


def preflight(selected_label=None):
    profiles = connect_profiles(selected_label)
    if not profiles:
        return 1
    failed = False
    for profile in profiles:
        try:
            profile.preflight()
            print(f"[2h-deep-think] {profile.label}: Deep Think ready; Personal Intelligence off.")
        except Exception as exc:
            failed = True
            print(f"[2h-deep-think] {profile.label}: preflight failed: {type(exc).__name__}: {exc}")
    return 1 if failed else 0


def run_once(
    *,
    dry_run=None,
    game_id=None,
    allow_in_progress=False,
    skip_status_refresh=False,
    no_slack=False,
    selected_profile=None,
    use_live_in_play=False,
    model="claude_fable",
):
    load_environment()
    if not use_live_in_play:
        use_live_in_play = os.getenv("HALFTIME_MODE", "").strip().lower() in ("live_in_play", "in_play", "live")

    if use_live_in_play:
        from sports.halftime_live_monitor import check_and_run_halftime_live_handicap
        check_and_run_halftime_live_handicap(
            dry_run=bool(dry_run),
            game_id=game_id,
            model=model,
            channel="betsy-live",
        )
        return 0

    if not is_deep_think_halftime_enabled():
        print(
            "[2h-deep-think] Google Deep Think browser automation is disabled. "
            "Use --live-in-play to run live in-play halftime handicaps, or set ENABLE_GOOGLE_DEEP_THINK=1 to enable Deep Think."
        )
        return 0

    if dry_run is None:
        dry_run = not is_deep_think_halftime_enabled()
    with advisory_run_lock() as acquired:
        if not acquired:
            print("[2h-deep-think] Another worker owns the advisory lock; skipping this cron tick.")
            return 0

        if not skip_status_refresh:
            refresh_target_statuses(dry_run=dry_run)

        candidates = fetch_candidates(game_id=game_id, allow_in_progress=allow_in_progress)
        if dry_run:
            if not candidates:
                print("[2h-deep-think] No eligible games.")
            for candidate in candidates:
                print(
                    f"[2h-deep-think] Would submit {candidate.sports_data_id}: "
                    f"{build_prompt(candidate, in_progress=allow_in_progress)}"
                )
            return 0

        post_ready_slack(no_slack=no_slack, sports_data_id=game_id)
        if not candidates:
            print("[2h-deep-think] No eligible halftime games.")
            return 0

        profiles = connect_profiles(selected_profile)
        if not profiles:
            print("[2h-deep-think] No Chrome debugging profile is available; games remain unclaimed.")
            return 1

        active = []
        attempted_ids = set()
        next_scan = time.monotonic() + 60
        max_wait = int(os.environ.get("GEMINI_DEEP_THINK_MAX_WAIT_MINUTES", "45")) * 60

        while True:
            for profile in profiles:
                while profile.available:
                    candidate = next(
                        (item for item in candidates if item.sports_data_id not in attempted_ids),
                        None,
                    )
                    if candidate is None:
                        break
                    attempted_ids.add(candidate.sports_data_id)
                    snapshot = claim_candidate(candidate, profile.label)
                    if snapshot is None:
                        continue
                    try:
                        prompt = build_prompt(
                            candidate,
                            in_progress=allow_in_progress,
                            pregame_context=render_pregame_prompt_context(snapshot),
                            snapshot=snapshot,
                        )
                        handle, baseline, chat_url = profile.submit(prompt)
                        submitted = time.monotonic()
                        record_chat_url(snapshot.pk, chat_url)
                        active.append(
                            ActiveQuery(
                                candidate=candidate,
                                snapshot_id=snapshot.pk,
                                profile=profile,
                                window_handle=handle,
                                baseline_response_count=baseline,
                                submitted_monotonic=submitted,
                                next_poll_monotonic=submitted + 180,
                                chat_url=chat_url,
                            )
                        )
                        print(
                            f"[2h-deep-think] Submitted {candidate.away_team} @ "
                            f"{candidate.home_team} in {profile.label}."
                        )
                    except ProfileQuotaExhausted as exc:
                        profile.quota_exhausted = True
                        print(
                            f"[2h-deep-think] {profile.label} quota reached: {exc}. "
                            "Releasing candidate for next available profile."
                        )
                        attempted_ids.discard(candidate.sports_data_id)
                        snapshot.second_half_deep_think_status = None
                        snapshot.save(update_fields=["second_half_deep_think_status"])
                        with connection.cursor() as cursor:
                            cursor.execute(
                                """
                                    UPDATE sports.data
                                    SET status = 'halftime', status_updated_at = NOW()
                                    WHERE id = %s AND LOWER(COALESCE(status, '')) = 'processing_deep_think'
                                """,
                                [candidate.sports_data_id],
                            )
                        continue
                    except Exception as exc:
                        record_failure(snapshot.pk, f"Submit failed: {type(exc).__name__}: {exc}")
                        print(f"[2h-deep-think] Submit failed for {candidate.sports_data_id}: {exc}")
                        post_ready_slack(no_slack=no_slack, sports_data_id=game_id)

            if not active:
                remaining = [c for c in candidates if c.sports_data_id not in attempted_ids]
                if not remaining:
                    post_ready_slack(no_slack=no_slack, sports_data_id=game_id)
                    return 0

            now_mono = time.monotonic()
            if now_mono >= next_scan:
                if not skip_status_refresh:
                    refresh_target_statuses(dry_run=False)
                discovered = fetch_candidates(game_id=game_id, allow_in_progress=allow_in_progress)
                known = {candidate.sports_data_id for candidate in candidates}
                candidates.extend(item for item in discovered if item.sports_data_id not in known)
                next_scan = now_mono + 60

            for query in list(active):
                now_mono = time.monotonic()
                if now_mono < query.next_poll_monotonic:
                    continue
                elapsed = now_mono - query.submitted_monotonic
                try:
                    response, chat_url = query.profile.poll(
                        query.window_handle,
                        query.baseline_response_count,
                    )
                    query.consecutive_errors = 0
                    query.chat_url = chat_url or query.chat_url
                    record_chat_url(query.snapshot_id, query.chat_url)
                    if response:
                        query.profile.release(query.window_handle)
                        active.remove(query)
                        record_completion(query.snapshot_id, response, query.chat_url)
                        print(
                            f"[2h-deep-think] Completed {query.candidate.sports_data_id} "
                            f"after {elapsed / 60:.1f}m."
                        )
                        post_ready_slack(no_slack=no_slack, sports_data_id=game_id)
                        continue
                    if elapsed >= max_wait:
                        raise TimeoutError(f"Deep Think exceeded {max_wait // 60} minutes")
                    query.next_poll_monotonic = now_mono + poll_interval_seconds(elapsed)
                except Exception as exc:
                    query.consecutive_errors += 1
                    if query.consecutive_errors < 5 and elapsed < max_wait:
                        print(
                            f"[2h-deep-think] Poll warning for {query.candidate.sports_data_id} "
                            f"(attempt {query.consecutive_errors}/5): {type(exc).__name__}: {exc}"
                        )
                        query.next_poll_monotonic = now_mono + 15
                        continue
                    query.profile.release(query.window_handle)
                    active.remove(query)
                    record_failure(
                        query.snapshot_id,
                        f"Polling failed: {type(exc).__name__}: {exc}",
                    )
                    print(f"[2h-deep-think] Polling failed for {query.candidate.sports_data_id}: {exc}")
                    post_ready_slack(no_slack=no_slack, sports_data_id=game_id)

            time.sleep(2)


def get_todays_halftime_targets(target_date=None):
    """
    Returns all NFL, CFB, and NBA games scheduled for target_date (default: today).
    """
    if target_date is None:
        try:
            target_date = (
                timezone.localdate()
                if timezone.is_aware(timezone.now())
                else timezone.now().date()
            )
        except Exception:
            target_date = timezone.now().date()

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT d.id, d.sport, d.away_team, d.home_team, d.date, d.status,
                   EXISTS (
                       SELECT 1 FROM sports_gameanalysissnapshot s
                       WHERE s.sports_data_id = d.id AND (
                           s.second_half_deep_think_text IS NOT NULL
                           OR s.second_half_deep_think_status IN ('complete', 'completed', 'failed')
                       )
                   ) AS has_deep_think
            FROM sports.data d
            WHERE UPPER(d.sport) IN ('NFL', 'CFB', 'NBA')
              AND d.date::date = %s
            ORDER BY d.date ASC, d.id ASC
            """,
            [target_date],
        )
        rows = cursor.fetchall()

    games = []
    for gid, sport, away, home, gdate, status, has_dt in rows:
        games.append({
            "id": gid,
            "sport": sport.upper(),
            "away_team": away,
            "home_team": home,
            "date": gdate,
            "status": (status or "").lower(),
            "has_deep_think": bool(has_dt),
        })
    return games


def has_placeholder_start_times(games):
    """
    Returns True if any game has a 00:00:00 start time (placeholder time).
    """
    for g in games:
        gdate = g.get("date")
        if gdate and hasattr(gdate, "hour"):
            if gdate.hour == 0 and gdate.minute == 0 and gdate.second == 0:
                return True
    return False


def calculate_game_halftime_window(game_start, lead_hours=1.0, max_hours=3.5):
    """
    Calculates the expected halftime polling window:
    Begins safely 1 hour after game start time, and spans up to 3.5 hours post-kickoff/tipoff.
    """
    poll_start = game_start + timedelta(hours=lead_hours)
    poll_end = game_start + timedelta(hours=max_hours)
    return poll_start, poll_end



def wait_for_start_times_if_needed(
    target_date=None,
    pause_seconds=900,
    max_wait_seconds=3600,
    sleeper=time.sleep,
):
    """
    Collects games for today. If any game has a 00:00:00 start time, pauses for
    15 minutes (or pause_seconds) and re-checks as update_start_times may populate it.
    """
    total_waited = 0
    while True:
        games = get_todays_halftime_targets(target_date=target_date)
        if not games:
            return games
        if not has_placeholder_start_times(games):
            return games

        if total_waited >= max_wait_seconds:
            print(
                f"[2h-deep-think] Waited {total_waited // 60}m for 00:00:00 start times to populate; "
                "proceeding with available schedule."
            )
            return games

        placeholder_count = sum(
            1 for g in games
            if g.get("date") and g["date"].hour == 0 and g["date"].minute == 0 and g["date"].second == 0
        )
        print(
            f"[2h-deep-think] Found {placeholder_count} game(s) with placeholder 00:00:00 start time. "
            f"Pausing for {pause_seconds // 60}m to allow update_start_times to populate..."
        )
        sleeper(pause_seconds)
        total_waited += pause_seconds


def run_halftime_scheduler(
    *,
    target_date=None,
    poll_interval=30,
    once=False,
    dry_run=None,
    sleeper=time.sleep,
    use_live_in_play=False,
    model="claude_fable",
):
    """
    Gathers today's NFL/CFB/NBA games (waiting 15m if placeholder 00:00:00 times exist),
    determines active halftime windows (starting 1 hour after kickoff/tipoff),
    and polls on a 30-second interval for games entering halftime.
    """
    load_environment()
    if not use_live_in_play:
        use_live_in_play = os.getenv("HALFTIME_MODE", "").strip().lower() in ("live_in_play", "in_play", "live") or os.getenv("ENABLE_HALFTIME_LIVE_HANDICAP", "0") == "1"

    if not use_live_in_play and not is_deep_think_halftime_enabled():
        print(
            "[2h-deep-think] Google Deep Think browser automation is disabled. "
            "Use --live-in-play to run live in-play halftime handicaps, or set ENABLE_GOOGLE_DEEP_THINK=1 to enable Deep Think."
        )
        return 0

    if dry_run is None:
        dry_run = not is_deep_think_halftime_enabled() if not use_live_in_play else False

    tag = "[halftime-live]" if use_live_in_play else "[2h-deep-think]"
    games = wait_for_start_times_if_needed(target_date=target_date, sleeper=sleeper)
    if not games:
        print(f"{tag} No NFL, CFB, or NBA games scheduled today.")
        return 0

    print(f"{tag} Found {len(games)} NFL/CFB/NBA game(s) for today:")
    now = timezone.now()
    active_windows = []
    for g in games:
        gdate = g["date"]
        p_start, p_end = calculate_game_halftime_window(gdate)
        active_windows.append((g, p_start, p_end))
        print(
            f"  • [{g['sport']}] {g['away_team']} @ {g['home_team']} "
            f"(Start: {gdate.strftime('%I:%M %p')}, Halftime Poll: {p_start.strftime('%I:%M %p')} - {p_end.strftime('%I:%M %p')})"
        )

    if once:
        in_window = []
        for g, p_start, p_end in active_windows:
            p_s, n = _normalize_pair(p_start, now)
            p_e, _ = _normalize_pair(p_end, now)
            is_active = (p_s <= n <= p_e) or g.get("status") in ("inprogress", "halftime")
            already_done = g["has_deep_think"]
            if use_live_in_play:
                try:
                    from sports.halftime_live_monitor import is_game_already_handicapped
                    already_done = is_game_already_handicapped(g["id"])
                except Exception:
                    pass
            if is_active and not already_done and g["status"] != "final":
                in_window.append(g)
        if in_window:
            print(f"{tag} {len(in_window)} game(s) in active halftime polling window. Running one pass...")
            return run_once(dry_run=dry_run, use_live_in_play=use_live_in_play, model=model)
        else:
            print(f"{tag} No games currently in active halftime window.")
            return 0

    while True:
        now = timezone.now()
        current_games = get_todays_halftime_targets(target_date=target_date)
        pending_in_window = []
        future_windows = []
        for g in current_games:
            already_done = g["has_deep_think"]
            if use_live_in_play:
                try:
                    from sports.halftime_live_monitor import is_game_already_handicapped
                    already_done = is_game_already_handicapped(g["id"])
                except Exception:
                    pass
            if already_done or g["status"] == "final":
                continue
            gdate = g["date"]
            p_start, p_end = calculate_game_halftime_window(gdate)
            p_s, n = _normalize_pair(p_start, now)
            p_e, _ = _normalize_pair(p_end, now)
            is_active = (p_s <= n <= p_e) or (g.get("status") in ("inprogress", "halftime") and n <= p_e)
            if is_active:
                pending_in_window.append(g)
            elif n < p_s:
                future_windows.append((g, p_start))

        if pending_in_window:
            print(f"{tag} Polling {len(pending_in_window)} game(s) in halftime window ({poll_interval}s interval)...")
            run_once(dry_run=dry_run, use_live_in_play=use_live_in_play, model=model)
            sleeper(poll_interval)
        elif future_windows:
            earliest_next = min(p_start for _, p_start in future_windows)
            e_norm, n_norm = _normalize_pair(earliest_next, now)
            wait_seconds = max(10, min(300, (e_norm - n_norm).total_seconds()))
            print(f"{tag} Next halftime window opens at {earliest_next.strftime('%I:%M %p')}. Sleeping {wait_seconds:.0f}s...")
            sleeper(wait_seconds)
        else:
            print(f"{tag} All today's NFL/CFB/NBA games have finished or passed their halftime windows. Exiting.")
            break

    return 0

