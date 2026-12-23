#!/usr/bin/env python3
import sys
import os
import argparse
import json
import re
import hashlib
import urllib.request
from collections import Counter, defaultdict
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
PICKALERTS_SLACK_TOKEN_ENVS = ("PICKALERTS_SLACK_TOKEN", "PICKALERTS_BOT_TOKEN")
OPENAI_SLACK_TOKEN_ENVS = ("OPENAI_SLACK_TOKEN", "SLACK_OPENAI_TOKEN", "SLACK_OPENAI_API_TOKEN")
GEMINI_SLACK_TOKEN_ENVS = ("GEMINI_SLACK_TOKEN", "SLACK_GEMINI_TOKEN", "SLACK_GEMINI_API_TOKEN")
CLAUDE_SLACK_TOKEN_ENVS = ("CLAUDE_SLACK_TOKEN", "SLACK_CLAUDE_TOKEN", "SLACK_CLAUDE_API_TOKEN")
GROK_SLACK_TOKEN_ENVS = ("GROK_SLACK_TOKEN", "SLACK_GROK_TOKEN", "SLACK_GROK_API_TOKEN")
LEGACY_SLACK_TOKEN_ENVS = ("SLACK_API_KEY", "SLACK_API_TOKEN", "SLACK_BOT_TOKEN")

# Map rounded scores to configured custom Slack emoji names.
NUMBER_EMOJI = {
    0:  '0-0',
    0.5:  '0-5',
    1:  '1-0',
    1.5:  '1-5',
    2:  '2-0',
    2.5:  '2-5',
    3:  '3-0',
    3.5:  '3-5',
    4:  '4-0',
    4.5:  '4-5',
    5:  '5-0',
    5.5:  '5-5',
    6:  '6-0',
    6.5:  '6-5',
    7:  '7-0',
    7.5:  '7-5',
    8:  '8-0',
    8.5:  '8-5',
    9:  '9-0',
    9.5:  '9-5',
    10: '10-0',
}

VSIN_AI_SORTED_CHANNEL_ID = os.getenv(
    "VSIN_AI_SORTED_CHANNEL_ID",
    os.getenv("VSIN_NHL_AI_SORTED_CHANNEL_ID", "C0C5KRJ2SGK"),
)

CHANNEL_ID_MAP = {
    "worldcup": "C04CE1FSSHE",
    "world-cup": "C04CE1FSSHE",
    "soccer": "C04CE1FSSHE",
    "soc": "C04CE1FSSHE",
    "olympics": "C0BT3DDB83W",
    "oly": "C0BT3DDB83W",
    "mlb": "C0BSVKPPHA9",
    "baseball": "C0BSVKPPHA9",
    "tennis": "C0790JSAEA2",
    "cfb": "C0BT0SXTM5X",
    "nfl": "C0BSZNJKPR8",
    "xfb": "C0BSZNJKPR8",
    "ufl": "C0BSZNJKPR8",
    "xfl": "C0BSZNJKPR8",
    "hockey": "C0BTU2YQQ3A",
    "nhl": "C0BTU2YQQ3A",
    "nba": "C0BSXP38762",
    "wnba": "C0BTU2155C0",
    "cbb": "C0BSJDBTV1D",
    "ncaab": "C0BSJDBTV1D",
    "ufc": "C04C2V39H4Z",
    "mma": "C04C2V39H4Z",
    "box": "C04C2V39H4Z",
    "boxing": "C04C2V39H4Z",
    "cbase": "C08QNSMQYCD",
    "cba": "C08QNSMQYCD",
    "ai-service-plays": "C0AKB9QPHJ8",
    "general": "CJCTM9SBA",
    "betsy-knn": "C02L4QT5GGZ",
    "besty-knn": "C02L4QT5GGZ",
    "betsy": "CJ6HJ8GAD",
    "betsy-watchfrog": os.getenv("BETSY_WATCHFROG_CHANNEL_ID", "C0CKXSZFC4A"),
    "betsy_watchfrog": os.getenv("BETSY_WATCHFROG_CHANNEL_ID", "C0CKXSZFC4A"),
    "watchfrog": os.getenv("BETSY_WATCHFROG_CHANNEL_ID", "C0CKXSZFC4A"),
    "betsy-live": os.getenv("BETSY_LIVE_CHANNEL_ID", "C0C2JCDNTLK"),
    "goldmine-props": os.getenv("GOLDMINE_PROPS_CHANNEL_ID", "C0CHGFTG9AN"),
    "goldmine_props": os.getenv("GOLDMINE_PROPS_CHANNEL_ID", "C0CHGFTG9AN"),
    **(
        {
            "propawinnabaego": os.getenv("PROPAWINNABAEGO_CHANNEL_ID"),
            "propawinnabago": os.getenv("PROPAWINNABAEGO_CHANNEL_ID"),
            "propaloooza": os.getenv("PROPAWINNABAEGO_CHANNEL_ID"),
            "propalooza": os.getenv("PROPAWINNABAEGO_CHANNEL_ID"),
        }
        if os.getenv("PROPAWINNABAEGO_CHANNEL_ID")
        else {}
    ),
    "ref-ai-totals": os.getenv("REF_AI_TOTALS_CHANNEL_ID", "C0CHEL60KBQ"),
    "ref_ai_totals": os.getenv("REF_AI_TOTALS_CHANNEL_ID", "C0CHEL60KBQ"),
    "player-props": os.getenv("PLAYER_PROPS_CHANNEL_ID", "C0C5KRJ2SGK"),
    "playerprops": os.getenv("PLAYER_PROPS_CHANNEL_ID", "C0C5KRJ2SGK"),
    "props": os.getenv("PLAYER_PROPS_CHANNEL_ID", "C0C5KRJ2SGK"),
    "vsin-nhl-ai-sorted": VSIN_AI_SORTED_CHANNEL_ID,
    "vsin-ai-sorted": VSIN_AI_SORTED_CHANNEL_ID,
    "vsin_ai_sorted": VSIN_AI_SORTED_CHANNEL_ID,
    **({k: os.getenv("GOATS_CHANNEL_ID", "").strip() for k in ("goats", "goat", "sicsports", "sic", "sicscore", "sicpicks")} if os.getenv("GOATS_CHANNEL_ID", "").strip() else {}),
    "euro": "C0CBNUS854N",
    "eur": "C0CBNUS854N",
    "euroleague": "C0CBNUS854N",
    "euro-league": "C0CBNUS854N",
    "perplexity": "C08RHLSUJJH",
}

BLOCK_FALLBACK_ERRORS = {"invalid_blocks", "invalid_arguments"}
SLACK_BUTTON_VALUE_MAX = 2000  # Slack Block Kit limit for button `value`
slack_client = None
TOKEN_SOURCE = "unset"


def slack_escape(value):
    if not value:
        return ""
    text = str(value)
    # Match Slack mrkdwn links <https://...|text>, <https://...>, user/channel mentions <@...>, <!subteam^...>, <!date^...>
    link_pattern = re.compile(r"(<https?://[^>|]+(?:\|[^>]+)?>|<@[A-Z0-9]+>|<![^>]+>)")
    parts = []
    last_idx = 0
    for match in link_pattern.finditer(text):
        non_link = text[last_idx:match.start()]
        non_link = non_link.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        parts.append(non_link)
        parts.append(match.group(0))
        last_idx = match.end()
    non_link = text[last_idx:]
    non_link = non_link.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    parts.append(non_link)
    return "".join(parts)


def format_threshold_link(threshold_val):
    if not threshold_val:
        return ""
    val = str(threshold_val).strip()
    if "<http" in val:
        return val
    m_nhl_dt = re.search(r"\bNHL[-_\s]*(?:Live[-_\s]*)?DT[-_\s]*(\d+)\b", val, re.I)
    if m_nhl_dt:
        dt_num = m_nhl_dt.group(1)
        link = f"<https://betsy.gpt-bet.com/betsy/live-shot-quality/glossary/#nhl-dt-{dt_num}|NHL-DT-{dt_num}>"
        return (val[:m_nhl_dt.start()] + link + val[m_nhl_dt.end():]).strip()
    m_nba_sq = re.search(r"\b(?:NBA\s+Shot\s+Quality(?:\s+&\s+Starter\s+Rotation)?(?:\s+Model)?|Shot\s+Quality\s+&\s+Starter\s+Rotation\s+Model)\b", val, re.I)
    if m_nba_sq:
        label = m_nba_sq.group(0)
        link = f"<https://betsy.gpt-bet.com/betsy/live-shot-quality/glossary/#nba-shot-quality-live|{label}>"
        return (val[:m_nba_sq.start()] + link + val[m_nba_sq.end():]).strip()
    m_leaf = re.search(r"(?:Decision Tree\s*\(\s*Leaf\s*(\d+)\s*\)|Decision Tree\s*Leaf\s*(\d+)|Leaf\s*(\d+))", val, re.I)
    if m_leaf:
        leaf_num = m_leaf.group(1) or m_leaf.group(2) or m_leaf.group(3)
        link = f"<https://betsy.gpt-bet.com/betsy/decision-tree/glossary#decision-trees|Decision Tree (Leaf {leaf_num})>"
        return (val[:m_leaf.start()] + link + val[m_leaf.end():]).strip()
    m_tennis = re.search(r"(?:Tennis\s*(?:Decision Tree\s*)?(?:Rule|DT)\s*(\d+)|Tennis\s*Rule\s*(\d+)|Rule\s*(\d+))", val, re.I)
    if m_tennis:
        rule_num = m_tennis.group(1) or m_tennis.group(2) or m_tennis.group(3)
        link = f"<https://betsy.gpt-bet.com/betsy/decision-tree/glossary#tennis-decision-tree|Tennis Decision Tree (Rule {rule_num})>"
        return (val[:m_tennis.start()] + link + val[m_tennis.end():]).strip()
    return val


def strip_markdown_links(value):
    if not value:
        return ""
    text = str(value)
    result = []
    i = 0
    pattern = re.compile(r"\]\(([^)]+)\)")
    while i < len(text):
        m = pattern.search(text, i)
        if not m:
            result.append(text[i:])
            break
        close_bracket_idx = m.start()
        url_end_idx = m.end()
        depth = 0
        open_idx = -1
        for j in range(close_bracket_idx - 1, -1, -1):
            if text[j] == "]":
                depth += 1
            elif text[j] == "[":
                if depth == 0:
                    open_idx = j
                    break
                else:
                    depth -= 1
        if open_idx != -1:
            result.append(text[i:open_idx])
            anchor = text[open_idx + 1:close_bracket_idx]
            result.append(strip_markdown_links(anchor))
            i = url_end_idx
        else:
            result.append(text[i:close_bracket_idx + 1])
            i = close_bracket_idx + 1
    res = "".join(result)
    res = re.sub(r"\[(.*?)\]\(/[^)]+\)", r"\1", res)
    res = re.sub(r"\(/[^)]+\)", "", res)
    res = re.sub(r"<[^>]+>", "", res)
    return re.sub(r"\s+", " ", res.replace("\xa0", " ")).strip()


def strip_slack_emphasis(value):
    return str(value).replace("*", "").strip()


def clean_alert_value(value):
    return strip_slack_emphasis(value).strip().rstrip(",")


def block_text(text_type, text):
    return {
        "type": text_type,
        "text": text[:3000],
    }


def mrkdwn(text):
    return block_text("mrkdwn", text)


def field_mrkdwn(text):
    return {
        "type": "mrkdwn",
        "text": text[:2000],
    }


def describe_slack_error(error):
    response = getattr(error, "response", {}) or {}
    error_code = response.get("error", "unknown_error")
    metadata = response.get("response_metadata", {}) or {}
    messages = metadata.get("messages") or []
    if messages:
        return f"{error_code}: {'; '.join(messages)}"
    return error_code


def first_env_value(names):
    for name in names:
        value = os.getenv(name)
        if value:
            return value, name
    return None, None


def load_dotenv(path):
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, value)


_SLACK_TOKEN_HEALTH_CACHE = {}
_DEAD_SLACK_AUTH_ERRORS = frozenset({
    "invalid_auth",
    "account_inactive",
    "token_revoked",
    "not_authed",
    "token_expired",
})


def _is_slack_token_alive(token):
    if not token:
        return False
    if token in _SLACK_TOKEN_HEALTH_CACHE:
        return _SLACK_TOKEN_HEALTH_CACHE[token]
    alive = True
    try:
        req = urllib.request.Request(
            "https://slack.com/api/auth.test",
            method="POST",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
        if data.get("ok") is False and data.get("error") in _DEAD_SLACK_AUTH_ERRORS:
            alive = False
    except Exception:
        alive = True
    _SLACK_TOKEN_HEALTH_CACHE[token] = alive
    return alive


def resolve_slack_token(parsed_args):
    provider = parsed_args.slack_provider
    if provider is None and parsed_args.update_score_db_openai:
        provider = "openai"
    if provider is None and parsed_args.update_score_db_gemini:
        provider = "gemini"
    if provider is None and parsed_args.update_score_db_claude:
        provider = "claude"

    provider_envs = {
        "openai": OPENAI_SLACK_TOKEN_ENVS + ("SLACK_API_TOKEN",),
        "gemini": GEMINI_SLACK_TOKEN_ENVS + ("SLACK_API_KEY",),
        "claude": CLAUDE_SLACK_TOKEN_ENVS + ("SLACK_API_KEY",),
        "grok": GROK_SLACK_TOKEN_ENVS,
    }
    if provider in provider_envs:
        token, source = first_env_value(provider_envs[provider])
        if token:
            if _is_slack_token_alive(token):
                return token, source
            print(
                f"[post_slack] Provider token {source} inactive/invalid; "
                f"falling back to PICKALERTS_SLACK_TOKEN.",
                flush=True,
            )

    token, source = first_env_value(PICKALERTS_SLACK_TOKEN_ENVS)
    if token:
        return token, source

    token, source = first_env_value(LEGACY_SLACK_TOKEN_ENVS)
    if token:
        return token, source

    return None, "unset"


def add_reaction(channel, name, timestamp, label):
    try:
        slack_client.reactions_add(
            channel=channel,
            name=name,
            timestamp=timestamp
        )
        print(f"Added {label} reaction :{name}: to {timestamp}.")
        return True
    except SlackApiError as e:
        response = getattr(e, "response", {}) or {}
        error_code = response.get("error")
        if error_code == "already_reacted":
            print(
                f"Skipped {label} reaction :{name}: on {timestamp}; "
                f"Slack says the {TOKEN_SOURCE} token already added that emoji."
            )
            return False
        print(f"Error adding {label} reaction :{name}: {describe_slack_error(e)}")
        return False


def round_reaction_score(score):
    return min(10.0, max(0.0, round(score * 2) / 2))


def update_pick_analysis_db(score_column, text_column, score, analysis_text, slack_message_id):
    try:
        import psycopg2
    except ImportError as exc:
        print(f"Error updating DB: psycopg2 unavailable: {exc}")
        return

    try:
        slack_message_id = float(slack_message_id)
    except (TypeError, ValueError) as exc:
        print(f"Error updating DB: invalid slack_message_id {slack_message_id!r}: {exc}")
        return

    sql = (
        f"UPDATE temp.picks "
        f"SET {score_column} = %s, {text_column} = %s "
        f"WHERE slack_message_id = %s"
    )
    db_dsn = (
        os.environ.get("SPORTS_DB_DSN")
        or f"dbname='sports' user='postgres' host='{os.environ.get('PGHOST', 'localhost')}' port='{os.environ.get('PGPORT', '5432')}'"
    )
    try:
        with psycopg2.connect(db_dsn) as conn:
            with conn.cursor() as cursor:
                cursor.execute(sql, (score, analysis_text, slack_message_id))
                print(f"Updated DB temp.picks row count: {cursor.rowcount}")
    except Exception as exc:
        print(f"Error updating DB ({score_column}, {text_column}): {exc}")


def parse_alert_line(line):
    cleaned = line.strip()
    for prefix in (
        "⚽ SOCCER SPREAD ALERT!:",
        "⚽ SOCCER SPREAD ALERT:",
        "SOCCER SPREAD ALERT!:",
        "SOCCER SPREAD ALERT:",
        "⚽ SOCCER TOTAL ALERT!:",
        "⚽ SOCCER TOTAL ALERT:",
        "SOCCER TOTAL ALERT!:",
        "SOCCER TOTAL ALERT:",
        "⚽ SOCCER ML ALERT!:",
        "⚽ SOCCER ML ALERT:",
        "SOCCER ML ALERT!:",
        "SOCCER ML ALERT:",
        "🌳 🏥 10+ HEALTH GAP ALERT!:",
        "🌳 🏥 10+ HEALTH GAP ALERT:",
        "10+ HEALTH GAP ALERT!:",
        "10+ HEALTH GAP ALERT:",
        "🌳 🏥 HEALTH DECISION TREE ALERT!:",
        "🌳 🏥 HEALTH DECISION TREE ALERT:",
        "HEALTH DECISION TREE ALERT!:",
        "HEALTH DECISION TREE ALERT:",
        "🌳 🎾 DECISION TREE ALERT!:",
        "🌳 🎾 DECISION TREE ALERT:",
        "🌳 🎯 DECISION TREE ALERT!:",
        "🌳 🎯 DECISION TREE ALERT:",
        "🎯 DECISION TREE ALERT!:",
        "🎯 DECISION TREE ALERT:",
        "🌳 🏀 NBA ALERT!:",
        "🌳 🏀 NBA ALERT:",
        "🏀 NBA ALERT!:",
        "🏀 NBA ALERT:",
        "NBA ALERT!:",
        "NBA ALERT:",
        "🌳 🏀 NBA PRESEASON ALERT!:",
        "🌳 🏀 NBA PRESEASON ALERT:",
        "🏀 NBA PRESEASON ALERT!:",
        "🏀 NBA PRESEASON ALERT:",
        "NBA PRESEASON ALERT!:",
        "NBA PRESEASON ALERT:",
        "🌳 DECISION TREE ALERT!:",
        "🌳 DECISION TREE ALERT:",
        "DECISION TREE ALERT!:",
        "DECISION TREE ALERT:",
        "⭐ COMPOSITE SCORE ALERT!:",
        "⭐ COMPOSITE SCORE ALERT:",
        "COMPOSITE SCORE ALERT!:",
        "COMPOSITE SCORE ALERT:",
        "📢 MANUAL ANALYSIS!:",
        "📢 MANUAL ANALYSIS:",
        "MANUAL ANALYSIS!:",
        "MANUAL ANALYSIS:",
        "🏥 DR. CHAO OFFICIAL PLAY!:",
        "🏥 DR. CHAO OFFICIAL PLAY:",
        "DR. CHAO OFFICIAL PLAY!:",
        "DR. CHAO OFFICIAL PLAY:",
        "🏒 JD OFFICIAL PLAY!:",
        "🏒 JD OFFICIAL PLAY:",
        "JD OFFICIAL PLAY!:",
        "JD OFFICIAL PLAY:",
        "🎯 TENNIS LIVE EDGE: 0-1 FAVORITE SIGNS OF LIFE!:",
        "🎯 TENNIS LIVE EDGE: 0-1 FAVORITE SIGNS OF LIFE:",
        "TENNIS LIVE EDGE: 0-1 FAVORITE SIGNS OF LIFE!:",
        "TENNIS LIVE EDGE: 0-1 FAVORITE SIGNS OF LIFE:",
        "🎯 TENNIS LIVE EDGE: UNBREAKABLE S1 WINNER TANKING SET 2!:",
        "🎯 TENNIS LIVE EDGE: UNBREAKABLE S1 WINNER TANKING SET 2:",
        "TENNIS LIVE EDGE: UNBREAKABLE S1 WINNER TANKING SET 2!:",
        "TENNIS LIVE EDGE: UNBREAKABLE S1 WINNER TANKING SET 2:",
        "🎯 SHOT QUALITY & ROTATION LIVE EDGE!:",
        "🎯 SHOT QUALITY & ROTATION LIVE EDGE:",
        "⚡ SHOT QUALITY & ROTATION LIVE EDGE!:",
        "⚡ SHOT QUALITY & ROTATION LIVE EDGE:",
        "SHOT QUALITY & ROTATION LIVE EDGE!:",
        "SHOT QUALITY & ROTATION LIVE EDGE:",
        "🏒 :live: NHL INTERMISSION LIVE EDGE!:",
        "🏒 :live: NHL INTERMISSION LIVE EDGE:",
        "🎯 :live: NHL INTERMISSION LIVE EDGE!:",
        "🎯 :live: NHL INTERMISSION LIVE EDGE:",
        ":live: NHL INTERMISSION LIVE EDGE!:",
        ":live: NHL INTERMISSION LIVE EDGE:",
        "🏒 NHL INTERMISSION LIVE EDGE!:",
        "🏒 NHL INTERMISSION LIVE EDGE:",
        "🎯 NHL INTERMISSION LIVE EDGE!:",
        "🎯 NHL INTERMISSION LIVE EDGE:",
        "NHL INTERMISSION LIVE EDGE!:",
        "NHL INTERMISSION LIVE EDGE:",
        "⚡ LIVE BETTING OPPORTUNITY!:",
        "⚡ LIVE BETTING OPPORTUNITY:",
        "LIVE BETTING OPPORTUNITY!:",
        "LIVE BETTING OPPORTUNITY:",
        "30 MIN WARNING:",
        "20 MIN WARNING:",
        "MORNING REPORT:",
    ):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):].strip()
            break

    # Strip any dynamic emoji/word combination prefix ending in ALERT!:, ALERT:, WARNING:, REPORT:, or ANALYSIS:
    cleaned = re.sub(
        r"^(?:(?:🌳|🌲|🏥|🎾|🎯|🏀|🏒|⚽|⚡|⭐|📢|📣|🚨|:\w+:)\s*)*(?:[A-Z0-9_\s-]+?\s+)?(?:DECISION\s+TREE\s+ALERT|COMPOSITE\s+SCORE\s+ALERT|NBA\s+(?:PRESEASON\s+)?ALERT|SOCCER\s+(?:ML|SPREAD|TOTAL)\s+ALERT|MANUAL\s+ANALYSIS|LIVE\s+IN-?PLAY\s+ALERT|LIVE\s+IN-?PLAY\s+ANALYSIS|LIVE\s+BETTING\s+OPPORTUNITY(?:\s+ALERT)?|NHL\s+INTERMISSION\s+LIVE(?:\s+BETTING)?\s+EDGE|SHOT\s+QUALITY(?:\s+LUCK)?\s*(?:&|AND)?\s*(?:STARTER\s+)?ROTATION\s+LIVE(?:\s+BETTING)?\s+EDGE|TENNIS\s+LIVE\s+EDGE\s*:\s*[^:]+)!?\s*:\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()

    parsed = {
        "raw": line,
        "signals": "",
        "gametime": "",
        "sport": "",
        "instruction": "",
        "rotation": "",
        "matchup": "",
        "live_score": "",
        "pregame_line": "",
        "live_odds": "",
        "shooting_luck": "",
        "starter_rotation": "",
        "telemetry": "",
        "pregame_ai": "",
        "pregame_action": "",
        "knn_10": "",
        "record": "",
        "bovada_url": "",
        "covers_url": "",
        "original_url": "",
        "underdog_url": "",
        "cash": "",
        "spread_cash": "",
        "total_cash": "",
        "pg_pct": "",
        "pg_gap": "",
        "dk_pct": "",
        "dk_gap": "",
        "circa_pct": "",
        "circa_gap": "",
        "pg_gap_ml": "",
        "dk_gap_ml": "",
        "circa_gap_ml": "",
        "open": "",
        "close": "",
        "avg_bet": "",
        "max_bet": "",
    }

    line_match = re.match(
        r"^(?P<signals>(?:(?::[a-z0-9_+-]+:|[\U00010000-\U0010ffff\u2600-\u27bf])\s*)*)"
        r"(?:(?P<gametime>\d{1,2}:\d{2}\s+[AP]M(?:\s+(?:EDT|EST|ET|UTC))?|Soon|[0-9]{1,2}:[0-9]{2})\s+)?"
        r"(?:(?P<sport>(?!Take\b|VSiN\b)[A-Za-z0-9_+-]+)\s+)?"
        r"(?P<rest>.+)$",
        cleaned,
        re.IGNORECASE | re.DOTALL,
    )
    if not line_match:
        return parsed

    parsed.update({k: (line_match.group(k) or "").strip() for k in ("signals", "gametime", "sport")})
    rest = line_match.group("rest")

    DELIMITER_LOOKAHEAD = (
        r"(?=\s+(?:rotation number:|threshold:|comments:|comment:|matchup:|live_score:|pregame_line:|live_odds:|shooting_luck:|starter_rotation:|telemetry:|pregame_ai:|pregame_action:|knn_10:|record:|board_url:|bovada_url:|original_url:|underdog_url:|volume:|spread cash:|total cash:|cash:|"
        r"pk_move:|avg_cash:|avg_tickets:|avg_cash_side:|avg_tickets_side:|avg_cash_total:|avg_tickets_total:|"
        r"ai_score:|ai_summary:|url:|vsin:|pg%:|dk%:|\*?-?\d+(?:\.\d+)?%?\*?\s*(?:pg_gap|dk_gap|circa_gap|pg_gap_ml|dk_gap_ml|circa_gap_ml)|"
        r"open:|close:|ratio:|max bet:|average bet:)|$)"
    )

    side_match = re.match(
        r"(?P<instruction>Take\s+(?P<take_team>[^:\n]+?)\s+against\s+(?!(?:threshold:|comments:|comment:|rotation|volume:|matchup:|live_score:|pregame_line:|live_odds:|shooting_luck:|starter_rotation:|telemetry:|pregame_ai:|pregame_action:|knn_10:|record:|bovada_url:|avg_cash|ai_score|url|vsin))(?P<vs_team>[^:\n]+?))"
        + DELIMITER_LOOKAHEAD
        + r"\s*(?P<body>.*)$",
        rest,
        re.IGNORECASE | re.DOTALL,
    )
    total_match = re.match(
        r"(?P<instruction>Take\s+(?:OVER|UNDER)\s+[^:\n]+?\s+in\s+(?!(?:threshold:|comments:|comment:|rotation|volume:|matchup:|live_score:|pregame_line:|live_odds:|shooting_luck:|starter_rotation:|telemetry:|pregame_ai:|pregame_action:|knn_10:|record:|bovada_url:|avg_cash|ai_score|url|vsin))(?P<matchup>[^:\n]+?))"
        + DELIMITER_LOOKAHEAD
        + r"\s*(?P<body>.*)$",
        rest,
        re.IGNORECASE | re.DOTALL,
    )
    inst_match = re.match(
        r"(?P<instruction>(?:Take|VSiN Pick|Live In-Play:?)\s+[^:\n]+?)"
        + DELIMITER_LOOKAHEAD
        + r"\s*(?P<body>.*)$",
        rest,
        re.IGNORECASE | re.DOTALL,
    )

    if side_match:
        parsed["instruction"] = side_match.group("instruction").strip()
        parsed["matchup"] = f"{side_match.group('take_team')} vs {side_match.group('vs_team')}".strip()
        body = side_match.group("body")
    elif total_match:
        parsed["instruction"] = total_match.group("instruction").strip()
        parsed["matchup"] = total_match.group("matchup").strip()
        body = total_match.group("body")
    elif inst_match:
        parsed["instruction"] = inst_match.group("instruction").strip()
        body = inst_match.group("body")
        if "matchup:" in body:
            matchup_val = re.search(r"\bmatchup:\s*(?P<val>.+?)" + DELIMITER_LOOKAHEAD, body)
            if matchup_val:
                parsed["matchup"] = clean_alert_value(matchup_val.group("val"))
        else:
            matchup = body.split(" cash:", 1)[0].strip()
            max_bet_match = re.search(r"\s+max bet:\s+(?P<max_bet>\*?[-\d,.a-zA-Z]+\*?)$", matchup)
            if max_bet_match:
                parsed["max_bet"] = clean_alert_value(max_bet_match.group("max_bet"))
                matchup = matchup[:max_bet_match.start()].strip()
            parsed["matchup"] = matchup
    else:
        return parsed

    patterns = {
        "matchup": r"\bmatchup:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "live_score": r"\blive_score:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "pregame_line": r"\bpregame_line:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "live_odds": r"\blive_odds:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "shooting_luck": r"\bshooting_luck:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "starter_rotation": r"\bstarter_rotation:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "telemetry": r"\btelemetry:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "pregame_ai": r"\bpregame_ai:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "pregame_action": r"\bpregame_action:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "knn_10": r"\bknn_10:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "record": r"\brecord:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "cash": r"(?<!spread )(?<!total )\bcash:\s+(?P<value>\*?[-\d,.a-zA-Z]+\*?)",
        "spread_cash": r"\bspread cash:\s+(?P<value>\*?[-\d,.a-zA-Z]+\*?)",
        "total_cash": r"\btotal cash:\s+(?P<value>\*?[-\d,.a-zA-Z]+\*?)",
        "rotation": r"\brotation number:\s+(?P<value>\S+)",
        "volume": r"\bvolume:\s*(?P<value>\$?[0-9][0-9,.]*)",
        "threshold": r"\bthreshold:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "comments": r"\bcomments?:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "pk_move": r"\bpk_move:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "avg_cash": r"\bavg_cash:\s*(?P<value>[-\d,.%]+)",
        "avg_tickets": r"\bavg_tickets:\s*(?P<value>[-\d,.%]+)",
        "avg_cash_side": r"\bavg_cash_side:\s*(?P<value>[-\d,.%]+)",
        "avg_tickets_side": r"\bavg_tickets_side:\s*(?P<value>[-\d,.%]+)",
        "avg_cash_total": r"\bavg_cash_total:\s*(?P<value>[-\d,.%]+)",
        "avg_tickets_total": r"\bavg_tickets_total:\s*(?P<value>[-\d,.%]+)",
        "vsin": r"\bvsin:\s*(?P<value>.+?)" + DELIMITER_LOOKAHEAD,
        "ai_score": r"\bai_score:\s*(?P<value>\S+)",
        "super_ai_score": r"\b(?:super_ai_score|super_grok_fable_score|super_grok_fable_avg_score|super_score):\s*(?P<value>\S+)",
        "ai_summary": r"\bai_summary:\s*(?P<value>[\s\S]+?)" + DELIMITER_LOOKAHEAD,
        "url": r"\burl:\s*(?P<value>https?://\S+)",
        "board_url": r"\bboard_url:\s*(?P<value>https?://\S+)",
        "bovada_url": r"\bbovada_url:\s*(?P<value>https?://\S+)",
        "covers_url": r"\bcovers_url:\s*(?P<value>https?://\S+)",
        "original_url": r"\boriginal_url:\s*(?P<value>https?://\S+)",
        "underdog_url": r"\bunderdog_url:\s*(?P<value>https?://\S+)",
        "pg_pct": r"\bpg%:\s+(?P<value>-?\d+(?:\.\d+)?)",
        "dk_pct": r"\bdk%:\s+(?P<value>-?\d+(?:\.\d+)?)",
        "circa_pct": r"\bcirca_t%:\s+(?P<value>-?\d+(?:\.\d+)?)",
        "pg_gap": r"(?:\bpg%:\s+-?\d+(?:\.\d+)?\s+\*?(?P<value_from_total>-?\d+(?:\.\d+)?)%\s+gap\*?|\*?(?P<value>-?\d+(?:\.\d+)?)%\*?\s+pg_gap\b)",
        "dk_gap": r"(?:\bdk%:\s+-?\d+(?:\.\d+)?\s+\*?(?P<value_from_total>-?\d+(?:\.\d+)?)%\s+dk_gap\*?|\*?(?P<value>-?\d+(?:\.\d+)?)%\*?\s+dk_gap\b(?!_ml))",
        "circa_gap": r"(?:\bcirca_t%:\s+-?\d+(?:\.\d+)?\s+\*?(?P<value_from_total>-?\d+(?:\.\d+)?)%\s+circa_gap_t\*?|\*?(?P<value>-?\d+(?:\.\d+)?)%\*?\s+circa_gap\b(?!_ml))",
        "pg_gap_ml": r"\*?(?P<value>-?\d+(?:\.\d+)?)%\*?\s+pg_gap_ml\b",
        "dk_gap_ml": r"\*?(?P<value>-?\d+(?:\.\d+)?)%\*?\s+dk_gap_ml\b",
        "circa_gap_ml": r"\*?(?P<value>-?\d+(?:\.\d+)?)%\*?\s+circa_gap_ml\b",
        "open": r"\bopen:\s+(?P<value>\S+)",
        "close": r"\bclose:\s+(?P<value>\S+)",
        "avg_bet": r"\baverage bet:\s*(?P<value>[-\d,.]+)",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, body)
        if match:
            parsed[key] = clean_alert_value(match.groupdict().get("value") or match.groupdict().get("value_from_total"))

    if parsed.get("matchup"):
        parsed["matchup"] = re.sub(r"^(?:in|against)\s+", "", parsed["matchup"].strip(), flags=re.IGNORECASE).strip()

    return parsed


def format_alert_card_title(pick):
    inst = (pick.get("instruction") or "").strip()
    matchup = (pick.get("matchup") or "").strip()
    gametime = (pick.get("gametime") or "").strip()
    rotation = (pick.get("rotation") or "").strip()
    signals = (pick.get("signals") or "").strip()

    # Extract base instruction before matchup if matchup was appended to instruction
    if " in " in inst:
        base_inst = inst.split(" in ", 1)[0] + " in"
        if not matchup:
            matchup = inst.split(" in ", 1)[1].strip()
    elif " against " in inst:
        base_inst = inst.split(" against ", 1)[0] + " against"
        if not matchup:
            matchup = inst.split(" against ", 1)[1].strip()
    else:
        base_inst = inst

    # Unbold Take, bold the core play, keep trailing "in" / "against" unbolded
    m = re.match(
        r"^(?P<prefix>(?:VSiN Pick(?:\s*\([^)]+\))?:\s*)?Take\s+)(?P<play>.+?)(?P<suffix>\s+(?:in|against))?$",
        base_inst,
        re.IGNORECASE,
    )
    if m:
        prefix = m.group("prefix")
        play = m.group("play").strip()
        suffix = m.group("suffix") or ""

        # If total, uppercase OVER/UNDER and units like ROUNDS/POINTS/GAMES
        if re.match(r"^(?:OVER|UNDER)\b", play, re.IGNORECASE):
            play = play.upper()

        suffix_to_render = suffix if (suffix and not matchup) else ""
        line1 = f"{prefix}*{slack_escape(play)}*{suffix_to_render}".strip()
    else:
        line1 = f"*{slack_escape(inst)}*"

    if signals:
        line1 = f"{slack_escape(signals)} {line1}"

    lines = [line1]
    if matchup:
        clean_matchup = re.sub(r"^(?:in|against)\s+", "", matchup.strip(), flags=re.IGNORECASE).strip()
        clean_matchup = re.sub(r"\s+(?:vs|VS|@)\s+", " @ ", clean_matchup)
        lines.append(f"*Matchup:* {slack_escape(clean_matchup)}")

    time_parts = []
    if gametime:
        time_parts.append(f"Time: {gametime}")
    if rotation:
        time_parts.append(f"#{rotation}")
    if time_parts:
        lines.append(" | ".join(time_parts))

    return "\n".join(lines)


def format_alert_card_text(pick):
    lines = [format_alert_card_title(pick)]

    if pick.get("live_score"):
        lines.append(f"*Live Score:* {slack_escape(pick['live_score'])}")
    if pick.get("pregame_line"):
        lines.append(f"*Pregame Line:* {slack_escape(pick['pregame_line'])}")
    if pick.get("live_odds"):
        lines.append(f"*Live Odds:* {slack_escape(pick['live_odds'])}")
    if pick.get("shooting_luck"):
        lines.append(f"*Shot Quality & Luck:* {slack_escape(pick['shooting_luck'])}")
    if pick.get("starter_rotation"):
        lines.append(f"*Starter Rotation:* {slack_escape(pick['starter_rotation'])}")
    if pick.get("telemetry"):
        lines.append(f"*SofaScore Telemetry:* {slack_escape(pick['telemetry'])}")
    if pick.get("pregame_ai"):
        lines.append(f"*Pregame AI Score:* {slack_escape(pick['pregame_ai'])}")
    if pick.get("pregame_action"):
        lines.append(f"*Pregame Action & Near-Miss:* {slack_escape(pick['pregame_action'])}")
    if pick.get("knn_10"):
        lines.append(f"*Weighted Top-10 KNN (Dist + Month):* {slack_escape(pick['knn_10'])}")
    if pick.get("record"):
        lines.append(f"*Running Record (30D):* {slack_escape(pick['record'])}")
    if pick.get("threshold"):
        th_val = format_threshold_link(pick["threshold"])
        lines.append(f"*Threshold:* {slack_escape(th_val)}")
    if pick.get("comments"):
        lines.append(f"*Comments:* {slack_escape(pick['comments'])}")
    if pick.get("volume"):
        lines.append(f"*Volume:* {slack_escape(pick['volume'])}")

    line_move_val = pick.get("pk_move") or (f"{pick['open']} -> {pick['close']}" if pick.get("open") and pick.get("close") else None)
    if line_move_val:
        lines.append(f"*PK Line Movement:* {slack_escape(line_move_val)}")

    if pick.get("avg_cash_side") or pick.get("avg_tickets_side"):
        side_parts = []
        if pick.get("avg_cash_side"):
            side_parts.append(f"Cash: {pick['avg_cash_side']}")
        if pick.get("avg_tickets_side"):
            side_parts.append(f"Tickets: {pick['avg_tickets_side']}")
        lines.append(f"*Side Splits (on the away side):* " + " | ".join(side_parts))

    if pick.get("avg_cash_total") or pick.get("avg_tickets_total"):
        tot_parts = []
        if pick.get("avg_cash_total"):
            tot_parts.append(f"Cash: {pick['avg_cash_total']}")
        if pick.get("avg_tickets_total"):
            tot_parts.append(f"Tickets: {pick['avg_tickets_total']}")
        lines.append(f"*Total Splits (on the OVER):* " + " | ".join(tot_parts))

    if not pick.get("avg_cash_side") and not pick.get("avg_cash_total"):
        avg_splits_val = ""
        if pick.get("avg_cash") and pick.get("avg_tickets"):
            avg_splits_val = f"Cash: {pick['avg_cash']} | Tickets: {pick['avg_tickets']}"
        elif pick.get("avg_cash"):
            avg_splits_val = f"Cash: {pick['avg_cash']}"
        elif pick.get("avg_tickets"):
            avg_splits_val = f"Tickets: {pick['avg_tickets']}"
        if avg_splits_val:
            inst_upper = pick.get("instruction", "").upper()
            if "OVER" in inst_upper or "UNDER" in inst_upper or "TOTAL" in inst_upper:
                split_label = "*Avg Splits (on the OVER):*"
            else:
                split_label = "*Avg Splits (on the away side):*"
            lines.append(f"{split_label} {avg_splits_val}")

    if pick.get("spread_cash"):
        lines.append(f"*Spread cash:* {slack_escape(pick['spread_cash'])}")
    elif pick.get("cash"):
        lines.append(f"*Cash:* {slack_escape(pick['cash'])}")

    if pick.get("total_cash"):
        lines.append(f"*Total cash:* {slack_escape(pick['total_cash'])}")

    if pick.get("pg_gap"):
        pg_str = f"{pick['pg_pct']}% tickets / {pick['pg_gap']}%" if pick.get("pg_pct") else f"{pick['pg_gap']}%"
        lines.append(f"*PG gap:* {slack_escape(pg_str)}")

    if pick.get("dk_gap"):
        dk_str = f"{pick['dk_pct']}% tickets / {pick['dk_gap']}%" if pick.get("dk_pct") else f"{pick['dk_gap']}%"
        lines.append(f"*DK gap:* {slack_escape(dk_str)}")

    if pick.get("circa_gap"):
        circa_str = f"{pick['circa_pct']}% tickets / {pick['circa_gap']}%" if pick.get("circa_pct") else f"{pick['circa_gap']}%"
        lines.append(f"*Circa gap:* {slack_escape(circa_str)}")

    ml_gaps = []
    if pick.get("pg_gap_ml"):
        ml_gaps.append(f"PG {pick['pg_gap_ml']}%")
    if pick.get("dk_gap_ml"):
        ml_gaps.append(f"DK {pick['dk_gap_ml']}%")
    if pick.get("circa_gap_ml"):
        ml_gaps.append(f"Circa {pick['circa_gap_ml']}%")
    if ml_gaps:
        lines.append(f"*ML gaps:* " + " / ".join(ml_gaps))

    if pick.get("avg_bet"):
        lines.append(f"*Avg bet:* {slack_escape(pick['avg_bet'])}")
    if pick.get("max_bet"):
        lines.append(f"*Max bet:* {slack_escape(pick['max_bet'])}")

    return "\n".join(lines)


def build_pick_fields(pick):
    fields = []

    def add_field(label, value):
        if value:
            # Inline formatting without newline for space efficiency
            fields.append(field_mrkdwn(f"*{label}:* {slack_escape(value)}"))

    add_field("Live Score", pick.get("live_score"))
    add_field("Pregame Line", pick.get("pregame_line"))
    add_field("Live Odds", pick.get("live_odds"))
    add_field("Comments", pick.get("comments"))
    add_field("Threshold", pick.get("threshold"))
    add_field("Volume", pick.get("volume"))

    line_move_val = pick.get("pk_move") or (f"{pick['open']} -> {pick['close']}" if pick["open"] and pick["close"] else None)
    add_field("PK Line Movement", line_move_val)

    if pick.get("avg_cash_side") or pick.get("avg_tickets_side"):
        side_parts = []
        if pick.get("avg_cash_side"):
            side_parts.append(f"Cash: {pick['avg_cash_side']}")
        if pick.get("avg_tickets_side"):
            side_parts.append(f"Tickets: {pick['avg_tickets_side']}")
        add_field("Side Splits (on the away side)", " | ".join(side_parts))

    if pick.get("avg_cash_total") or pick.get("avg_tickets_total"):
        tot_parts = []
        if pick.get("avg_cash_total"):
            tot_parts.append(f"Cash: {pick['avg_cash_total']}")
        if pick.get("avg_tickets_total"):
            tot_parts.append(f"Tickets: {pick['avg_tickets_total']}")
        add_field("Total Splits (on the OVER)", " | ".join(tot_parts))

    if not pick.get("avg_cash_side") and not pick.get("avg_cash_total"):
        avg_splits_val = ""
        if pick.get("avg_cash") and pick.get("avg_tickets"):
            avg_splits_val = f"Cash: {pick['avg_cash']} | Tickets: {pick['avg_tickets']}"
        elif pick.get("avg_cash"):
            avg_splits_val = f"Cash: {pick['avg_cash']}"
        elif pick.get("avg_tickets"):
            avg_splits_val = f"Tickets: {pick['avg_tickets']}"
        if avg_splits_val:
            inst_upper = pick.get("instruction", "").upper()
            if "OVER" in inst_upper or "UNDER" in inst_upper or "TOTAL" in inst_upper:
                split_label = "Avg Splits (on the OVER)"
            else:
                split_label = "Avg Splits (on the away side)"
            add_field(split_label, avg_splits_val)

    add_field("Spread cash" if pick["spread_cash"] else "Cash", pick["spread_cash"] or pick["cash"])
    add_field("Total cash", pick["total_cash"])
    add_field("PG gap", f"{pick['pg_pct']}% tickets / {pick['pg_gap']}%" if pick["pg_pct"] and pick["pg_gap"] else f"{pick['pg_gap']}%" if pick["pg_gap"] else "")
    add_field("DK gap", f"{pick['dk_pct']}% tickets / {pick['dk_gap']}%" if pick["dk_pct"] and pick["dk_gap"] else f"{pick['dk_gap']}%" if pick["dk_gap"] else "")
    add_field("Circa gap", f"{pick['circa_pct']}% tickets / {pick['circa_gap']}%" if pick["circa_pct"] and pick["circa_gap"] else f"{pick['circa_gap']}%" if pick["circa_gap"] else "")
    ml_gaps = []
    if pick["pg_gap_ml"]:
        ml_gaps.append(f"PG {pick['pg_gap_ml']}%")
    if pick["dk_gap_ml"]:
        ml_gaps.append(f"DK {pick['dk_gap_ml']}%")
    if pick["circa_gap_ml"]:
        ml_gaps.append(f"Circa {pick['circa_gap_ml']}%")
    add_field("ML gaps", " / ".join(ml_gaps))
    add_field("Avg bet", pick["avg_bet"])
    add_field("Max bet", pick["max_bet"])

    return fields[:14]


def format_vsin_picks_alert(raw_vsin, url=""):
    """
    Formats attached VSiN picks for Slack alert cards:
    - Groups duplicate picks across multiple experts into:
      • *# Experts:* *{Pick Text}*
    - For unique picks with only 1 expert:
      • *{Expert Name}:* {Pick Text}
    - Displays first 5/6 unique picks; appends 'click for more' if exceeding limit.
    """
    if not raw_vsin:
        return ""

    if " | " in raw_vsin and not raw_vsin.startswith("•"):
        parts = [p.strip() for p in raw_vsin.split(" | ") if p.strip()]
    else:
        parts = [p.strip() for p in raw_vsin.splitlines() if p.strip()]

    grouped_picks = defaultdict(list)
    pick_original_text = {}

    for p in parts:
        p_clean = p.lstrip("• ").strip()
        if ":" in p_clean:
            expert, rest = p_clean.split(":", 1)
            expert = expert.strip()
            rest = rest.strip()
        else:
            expert = ""
            rest = p_clean

        norm_key = re.sub(r"\[.*?\]", "", rest).strip().lower()
        norm_key = re.sub(r"\s+", " ", norm_key)

        grouped_picks[norm_key].append(expert)
        if norm_key not in pick_original_text:
            pick_original_text[norm_key] = rest

    # Sort so picks with highest expert count appear at the top
    sorted_keys = sorted(
        grouped_picks.keys(),
        key=lambda k: len(grouped_picks[k]),
        reverse=True
    )

    bullets = []
    max_vsin = 6
    for norm_key in sorted_keys[:max_vsin]:
        experts = grouped_picks[norm_key]
        count = len(experts)
        display_text = pick_original_text[norm_key]

        if count > 1:
            bullets.append(f"• *{count} Experts:* *{display_text}*")
        else:
            single_expert = experts[0] if experts and experts[0] else "VSiN Expert"
            bullets.append(f"• *{single_expert}:* {display_text}")

    if len(sorted_keys) > max_vsin:
        if url:
            bullets.append(f"• <{url}|_click for more_>")
        else:
            bullets.append("• _click for more_")

    return "\n".join(bullets)


def split_alert_message(message):
    title = "Bet Alert"
    body = message.strip()

    prefixes = [
        ("🎯 TENNIS LIVE EDGE: 0-1 FAVORITE SIGNS OF LIFE!:", "🎯 🎾 Tennis Live Edge: 0-1 Favorite Signs of Life"),
        ("🎯 TENNIS LIVE EDGE: 0-1 FAVORITE SIGNS OF LIFE:", "🎯 🎾 Tennis Live Edge: 0-1 Favorite Signs of Life"),
        ("TENNIS LIVE EDGE: 0-1 FAVORITE SIGNS OF LIFE!:", "🎯 🎾 Tennis Live Edge: 0-1 Favorite Signs of Life"),
        ("TENNIS LIVE EDGE: 0-1 FAVORITE SIGNS OF LIFE:", "🎯 🎾 Tennis Live Edge: 0-1 Favorite Signs of Life"),
        ("🎯 TENNIS LIVE EDGE: UNBREAKABLE S1 WINNER TANKING SET 2!:", "🎯 🎾 Tennis Live Edge: Unbreakable S1 Winner Tanking Set 2"),
        ("🎯 TENNIS LIVE EDGE: UNBREAKABLE S1 WINNER TANKING SET 2:", "🎯 🎾 Tennis Live Edge: Unbreakable S1 Winner Tanking Set 2"),
        ("TENNIS LIVE EDGE: UNBREAKABLE S1 WINNER TANKING SET 2!:", "🎯 🎾 Tennis Live Edge: Unbreakable S1 Winner Tanking Set 2"),
        ("TENNIS LIVE EDGE: UNBREAKABLE S1 WINNER TANKING SET 2:", "🎯 🎾 Tennis Live Edge: Unbreakable S1 Winner Tanking Set 2"),
        ("🎯 SHOT QUALITY & ROTATION LIVE EDGE!:", "🎯 🏀 NBA Shot Quality Luck & Rotation Live Edge"),
        ("🎯 SHOT QUALITY & ROTATION LIVE EDGE:", "🎯 🏀 NBA Shot Quality Luck & Rotation Live Edge"),
        ("⚡ SHOT QUALITY & ROTATION LIVE EDGE!:", "🎯 🏀 NBA Shot Quality Luck & Rotation Live Edge"),
        ("⚡ SHOT QUALITY & ROTATION LIVE EDGE:", "🎯 🏀 NBA Shot Quality Luck & Rotation Live Edge"),
        ("SHOT QUALITY & ROTATION LIVE EDGE!:", "🎯 🏀 NBA Shot Quality Luck & Rotation Live Edge"),
        ("SHOT QUALITY & ROTATION LIVE EDGE:", "🎯 🏀 NBA Shot Quality Luck & Rotation Live Edge"),
        ("🏒 :live: NHL INTERMISSION LIVE EDGE!:", "🏒 :live: NHL Intermission Shot Quality & KNN Edge"),
        ("🏒 :live: NHL INTERMISSION LIVE EDGE:", "🏒 :live: NHL Intermission Shot Quality & KNN Edge"),
        ("🎯 :live: NHL INTERMISSION LIVE EDGE!:", "🎯 🏒 NHL Intermission Shot Quality & KNN Edge"),
        ("🎯 :live: NHL INTERMISSION LIVE EDGE:", "🎯 🏒 NHL Intermission Shot Quality & KNN Edge"),
        (":live: NHL INTERMISSION LIVE EDGE!:", "🏒 :live: NHL Intermission Shot Quality & KNN Edge"),
        (":live: NHL INTERMISSION LIVE EDGE:", "🏒 :live: NHL Intermission Shot Quality & KNN Edge"),
        ("🏒 NHL INTERMISSION LIVE EDGE!:", "🏒 NHL Intermission Shot Quality & KNN Edge"),
        ("🏒 NHL INTERMISSION LIVE EDGE:", "🏒 NHL Intermission Shot Quality & KNN Edge"),
        ("🎯 NHL INTERMISSION LIVE EDGE!:", "🎯 🏒 NHL Intermission Shot Quality & KNN Edge"),
        ("🎯 NHL INTERMISSION LIVE EDGE:", "🎯 🏒 NHL Intermission Shot Quality & KNN Edge"),
        ("NHL INTERMISSION LIVE EDGE!:", "🏒 NHL Intermission Shot Quality & KNN Edge"),
        ("NHL INTERMISSION LIVE EDGE:", "🏒 NHL Intermission Shot Quality & KNN Edge"),
        ("⚡ LIVE BETTING OPPORTUNITY!:", "⚡ Live Betting Opportunity!"),
        ("⚡ LIVE BETTING OPPORTUNITY:", "⚡ Live Betting Opportunity"),
        ("LIVE BETTING OPPORTUNITY!:", "⚡ Live Betting Opportunity!"),
        ("LIVE BETTING OPPORTUNITY:", "⚡ Live Betting Opportunity"),
        ("⚡ LIVE IN-PLAY ANALYSIS!:", "⚡ Live In-Play Analysis!"),
        ("⚡ LIVE IN-PLAY ANALYSIS:", "⚡ Live In-Play Analysis"),
        ("⚡ LIVE IN-PLAY ALERT!:", "⚡ Live In-Play Alert!"),
        ("⚡ LIVE IN-PLAY ALERT:", "⚡ Live In-Play Alert"),
        ("LIVE IN-PLAY ANALYSIS!:", "⚡ Live In-Play Analysis!"),
        ("LIVE IN-PLAY ANALYSIS:", "⚡ Live In-Play Analysis"),
        ("⚽ SOCCER SPREAD ALERT!:", "⚽ Soccer Spread Alert!"),
        ("⚽ SOCCER SPREAD ALERT:", "⚽ Soccer Spread Alert"),
        ("SOCCER SPREAD ALERT!:", "⚽ Soccer Spread Alert!"),
        ("SOCCER SPREAD ALERT:", "⚽ Soccer Spread Alert"),
        ("⚽ SOCCER TOTAL ALERT!:", "⚽ Soccer Total Alert!"),
        ("⚽ SOCCER TOTAL ALERT:", "⚽ Soccer Total Alert"),
        ("SOCCER TOTAL ALERT!:", "⚽ Soccer Total Alert!"),
        ("SOCCER TOTAL ALERT:", "⚽ Soccer Total Alert"),
        ("⚽ SOCCER ML ALERT!:", "⚽ Soccer ML Alert!"),
        ("⚽ SOCCER ML ALERT:", "⚽ Soccer ML Alert"),
        ("SOCCER ML ALERT!:", "⚽ Soccer ML Alert!"),
        ("SOCCER ML ALERT:", "⚽ Soccer ML Alert"),
        ("🌳 🏥 10+ HEALTH GAP ALERT!:", "🌳 🏥 10+ Health Gap Alert!"),
        ("🌳 🏥 10+ HEALTH GAP ALERT:", "🌳 🏥 10+ Health Gap Alert!"),
        ("10+ HEALTH GAP ALERT!:", "🌳 🏥 10+ Health Gap Alert!"),
        ("10+ HEALTH GAP ALERT:", "🌳 🏥 10+ Health Gap Alert!"),
        ("🌳 🏥 HEALTH DECISION TREE ALERT!:", "🌳 🏥 Health Decision Tree Alert!"),
        ("🌳 🏥 HEALTH DECISION TREE ALERT:", "🌳 🏥 Health Decision Tree Alert!"),
        ("HEALTH DECISION TREE ALERT!:", "🌳 🏥 Health Decision Tree Alert!"),
        ("HEALTH DECISION TREE ALERT:", "🌳 🏥 Health Decision Tree Alert!"),
        ("🌳 🎾 DECISION TREE ALERT!:", "🌳 🎾 Tennis Decision Tree Alert!"),
        ("🌳 🎾 DECISION TREE ALERT:", "🌳 🎾 Tennis Decision Tree Alert!"),
        ("🌳 🎯 DECISION TREE ALERT!:", "🌳 🎯 Decision Tree Alert!"),
        ("🌳 🎯 DECISION TREE ALERT:", "🌳 🎯 Decision Tree Alert!"),
        ("🎯 DECISION TREE ALERT!:", "🌳 🎯 Decision Tree Alert!"),
        ("🌳 🏀 NBA ALERT!:", "🌳 🏀 NBA Alert!"),
        ("🌳 🏀 NBA ALERT:", "🌳 🏀 NBA Alert!"),
        ("🏀 NBA ALERT!:", "🌳 🏀 NBA Alert!"),
        ("🏀 NBA ALERT:", "🌳 🏀 NBA Alert!"),
        ("NBA ALERT!:", "🌳 🏀 NBA Alert!"),
        ("NBA ALERT:", "🌳 🏀 NBA Alert!"),
        ("🌳 🏀 NBA PRESEASON ALERT!:", "🌳 🏀 NBA Alert!"),
        ("🌳 🏀 NBA PRESEASON ALERT:", "🌳 🏀 NBA Alert!"),
        ("🏀 NBA PRESEASON ALERT!:", "🌳 🏀 NBA Alert!"),
        ("🏀 NBA PRESEASON ALERT:", "🌳 🏀 NBA Alert!"),
        ("NBA PRESEASON ALERT!:", "🌳 🏀 NBA Alert!"),
        ("NBA PRESEASON ALERT:", "🌳 🏀 NBA Alert!"),
        ("🌳 DECISION TREE ALERT!:", "🌳 Decision Tree Alert!"),
        ("🌳 DECISION TREE ALERT:", "🌳 Decision Tree Alert!"),
        ("DECISION TREE ALERT!:", "🌳 Decision Tree Alert!"),
        ("DECISION TREE ALERT:", "🌳 Decision Tree Alert!"),
        ("⭐ COMPOSITE SCORE ALERT!:", "⭐ Composite Score Alert!"),
        ("⭐ COMPOSITE SCORE ALERT:", "⭐ Composite Score Alert!"),
        ("COMPOSITE SCORE ALERT!:", "⭐ Composite Score Alert!"),
        ("COMPOSITE SCORE ALERT:", "⭐ Composite Score Alert!"),
        ("📢 MANUAL ANALYSIS!:", "📢 Manual Analysis!"),
        ("📢 MANUAL ANALYSIS:", "📢 Manual Analysis"),
        ("MANUAL ANALYSIS!:", "📢 Manual Analysis!"),
        ("MANUAL ANALYSIS:", "📢 Manual Analysis"),
        ("🏥 DR. CHAO OFFICIAL PLAY!:", "🏥 Dr. Chao Official Play!"),
        ("🏥 DR. CHAO OFFICIAL PLAY:", "🏥 Dr. Chao Official Play"),
        ("DR. CHAO OFFICIAL PLAY!:", "🏥 Dr. Chao Official Play!"),
        ("DR. CHAO OFFICIAL PLAY:", "🏥 Dr. Chao Official Play"),
        ("🏒 JD OFFICIAL PLAY!:", "🏒 JD Official NHL Play!"),
        ("🏒 JD OFFICIAL PLAY:", "🏒 JD Official NHL Play"),
        ("JD OFFICIAL PLAY!:", "🏒 JD Official NHL Play!"),
        ("JD OFFICIAL PLAY:", "🏒 JD Official NHL Play"),
        ("🏒 JONATHAN DAVIS OFFICIAL PLAY!:", "🏒 JD Official NHL Play!"),
        ("🏒 JONATHAN DAVIS OFFICIAL PLAY:", "🏒 JD Official NHL Play"),
        (":moneybag:", "Money Alert"),
        ("20 MIN WARNING:", "20 Min Warning"),
        ("30 MIN WARNING:", "30 Min Warning"),
        ("MORNING REPORT:", "Morning Report"),
    ]
    for prefix, prefix_title in prefixes:
        if body.startswith(prefix):
            title = prefix_title
            body = body[len(prefix):].strip()
            break

    raw_lines = [line.strip() for line in body.splitlines() if line.strip()]
    lines = []
    for line in raw_lines:
        if lines and (line.startswith("•") or line.startswith("-") or not re.match(r'^(?::[a-z0-9_+-]+:\s*)*(?:\d{1,2}:\d{2}\s+[AP]M|Soon|\d+\s+MIN\s+WARNING|Take|VSiN\s+Pick|📢\s*MANUAL\s*ANALYSIS|⚡\s*LIVE\s*IN-PLAY\s*ANALYSIS|Live\s+In-Play|⚽|SOCCER|🌳|🌲|🏥|🎾|🎯|🏀|⭐|COMPOSITE\s+SCORE|NBA\s+ALERT|NBA\s+PRESEASON|HEALTH|DECISION\s+TREE)', line, re.I)):
            lines[-1] += "\n" + line
        else:
            lines.append(line)

    return title, lines


def build_action_button(text, action_id, value, style=None):
    button = {
        "type": "button",
        "text": {"type": "plain_text", "text": text, "emoji": True},
        "action_id": action_id,
        "value": value,
    }
    if style:
        button["style"] = style
    return button


def build_pick_actions(pick_text, mid, game_id, expert, sport):
    run_all_val = json.dumps({
        "mid": str(mid),
        "pick": pick_text,
        "expert": expert,
        "gameid": game_id,
        "sport": sport,
        "model": "all",
        "models": ["openai", "gemini", "claude"]
    })
    pass_val = json.dumps({
        "mid": str(mid),
        "pick": pick_text,
        "expert": expert,
        "gameid": game_id,
        "sport": sport
    })
    return {
        "type": "actions",
        "elements": [
            build_action_button("Run all models", f"all_models_analysis_{mid}", run_all_val, style="primary"),
            build_action_button("Pass Game", f"pass_game_{mid}", pass_val, style="danger")
        ]
    }


def build_displayed_splits_context(pick):
    lines = [
        f"Pick: {pick['instruction']}",
        f"Sport: {pick['sport']}",
        f"Rotation: {pick['rotation']}",
        f"Game: {pick['matchup']}",
        f"Game time: {pick['gametime']}",
    ]
    metric_labels = [
        ("Spread cash", "spread_cash"),
        ("Cash", "cash"),
        ("Total cash", "total_cash"),
        ("PG tickets", "pg_pct"),
        ("PG gap", "pg_gap"),
        ("DK tickets", "dk_pct"),
        ("DK gap", "dk_gap"),
        ("Circa tickets", "circa_pct"),
        ("Circa gap", "circa_gap"),
        ("PG ML gap", "pg_gap_ml"),
        ("DK ML gap", "dk_gap_ml"),
        ("Circa ML gap", "circa_gap_ml"),
        ("Open", "open"),
        ("Close", "close"),
        ("Avg bet", "avg_bet"),
        ("Max bet", "max_bet"),
    ]
    for label, key in metric_labels:
        if pick[key]:
            lines.append(f"{label}: {pick[key]}")
    return "\n".join(lines)


def stable_alert_mid(pick, line):
    source = "|".join([
        pick.get("sport", ""),
        pick.get("rotation", ""),
        pick.get("instruction", ""),
        pick.get("matchup", ""),
        pick.get("gametime", ""),
        line,
    ])
    digest = hashlib.md5(source.encode("utf-8")).hexdigest()
    digits = "".join(ch for ch in digest if ch.isdigit())
    return (digits or "0")[:7]


BOVADA_SPORT_PATHS = {
    "NFL": "football/nfl",
    "FOOTBALL": "football/nfl",
    "CFB": "football/college-football",
    "NCAAF": "football/college-football",
    "NCAAFB": "football/college-football",
    "NBA": "basketball/nba",
    "BASKETBALL": "basketball/nba",
    "CBB": "basketball/college-basketball",
    "NCAAB": "basketball/college-basketball",
    "WNBA": "basketball/wnba",
    "WNB": "basketball/wnba",
    "EUR": "basketball/europe",
    "EUROLEAGUE": "basketball/europe",
    "MLB": "baseball/mlb",
    "BASEBALL": "baseball/mlb",
    "CBA": "baseball/college-baseball",
    "CBASE": "baseball/college-baseball",
    "NHL": "hockey/nhl",
    "HOCKEY": "hockey/nhl",
    "TEN": "tennis",
    "TENNIS": "tennis",
    "ATP": "tennis",
    "WTA": "tennis",
    "SOC": "soccer",
    "SOCCER": "soccer",
    "UFC": "ufc-mma",
    "MMA": "ufc-mma",
    "BOX": "boxing",
    "BOXING": "boxing",
}


def get_bovada_sport_fallback_url(sport):
    sport_up = (sport or "").strip().upper()
    path = BOVADA_SPORT_PATHS.get(sport_up)
    if path:
        return f"https://www.bovada.lv/sports/{path}"
    return "https://www.bovada.lv/sports"


COVERS_SPORT_PATHS = {
    "NFL": "sports/nfl/matchups",
    "FOOTBALL": "sports/nfl/matchups",
    "CFB": "sports/ncaaf/matchups",
    "NCAAF": "sports/ncaaf/matchups",
    "NCAAFB": "sports/ncaaf/matchups",
    "NBA": "sports/nba/matchups",
    "BASKETBALL": "sports/nba/matchups",
    "CBB": "sports/ncaab/matchups",
    "NCAAB": "sports/ncaab/matchups",
    "WNBA": "sports/wnba/matchups",
    "WNB": "sports/wnba/matchups",
    "MLB": "sports/mlb/matchups",
    "BASEBALL": "sports/mlb/matchups",
    "NHL": "sports/nhl/matchups",
    "HOCKEY": "sports/nhl/matchups",
    "CFL": "sports/cfl/matchups",
    "SOC": "sport/soccer",
    "SOCCER": "sport/soccer",
    "UFC": "ufc",
    "MMA": "ufc",
}


def get_covers_sport_fallback_url(sport):
    sport_up = (sport or "").strip().upper()
    path = COVERS_SPORT_PATHS.get(sport_up)
    if path:
        return f"https://www.covers.com/{path}"
    return "https://www.covers.com/sports/nhl/matchups"


def resolve_covers_matchup_url(pick):
    """
    Resolves the exact Covers Matchup URL for an alert pick from:
    1) explicit `pick['covers_url']`,
    2) `sports.data.covers_matchup_url` by game_id (parsed from `pick['url']` or `pick['original_url']`),
    3) `temp.picks -> sports.data.covers_matchup_url` by VSiN mid,
    4) `sports.data.covers_matchup_url` by team/opponent names on recent games,
    5) fallback to the sport's Covers Matchups page (`https://www.covers.com/sports/<league>/matchups`).
    """
    explicit = (pick.get("covers_url") or "").strip()
    if explicit and "covers.com" in explicit:
        return explicit

    raw_pick_url = (pick.get("url") or pick.get("original_url") or "").strip()
    game_id = None
    vsin_mid = None
    if raw_pick_url:
        m_game = re.search(r"/games/(\d+)/", raw_pick_url)
        if m_game:
            game_id = int(m_game.group(1))
        m_vsin = re.search(r"/vsin/(\d+)/", raw_pick_url)
        if m_vsin:
            vsin_mid = int(m_vsin.group(1))

    try:
        import psycopg2
        db_dsn = (
            os.environ.get("SPORTS_DB_DSN")
            or f"dbname='sports' user='postgres' host='{os.environ.get('PGHOST', 'localhost')}' port='{os.environ.get('PGPORT', '5432')}'"
        )
        with psycopg2.connect(db_dsn) as conn:
            with conn.cursor() as cur:
                if game_id is not None:
                    cur.execute(
                        "SELECT covers_matchup_url, covers_id, sport FROM sports.data WHERE id = %s",
                        (game_id,),
                    )
                    r = cur.fetchone()
                    if r:
                        if r[0]:
                            return r[0]
                        if r[1]:
                            return f"https://www.covers.com/sports/game/{r[1]}"
                if vsin_mid is not None:
                    cur.execute(
                        """
                        SELECT d.covers_matchup_url, d.covers_id, COALESCE(d.sport, p.sport)
                        FROM temp.picks p
                        LEFT JOIN sports.data d ON d.id = p.sports_data_id
                        WHERE p.mid = %s
                        """,
                        (vsin_mid,),
                    )
                    r = cur.fetchone()
                    if r:
                        if r[0]:
                            return r[0]
                        if r[1]:
                            return f"https://www.covers.com/sports/game/{r[1]}"
                # Try matching by team/opponent or matchup string on today/upcoming games
                t1 = (pick.get("team") or "").strip()
                t2 = (pick.get("opponent") or "").strip()
                if not t1 and pick.get("matchup"):
                    mparts = re.split(r"\s+(?:@|vs\.?|at)\s+", pick["matchup"], maxsplit=1)
                    if len(mparts) == 2:
                        t1, t2 = mparts[0].strip(), mparts[1].strip()
                if t1:
                    cur.execute(
                        """
                        SELECT covers_matchup_url, covers_id
                        FROM sports.data
                        WHERE date >= CURRENT_DATE - INTERVAL '1 day'
                          AND (covers_matchup_url IS NOT NULL OR covers_id IS NOT NULL)
                          AND (away_team ILIKE %s OR home_team ILIKE %s)
                        ORDER BY ABS(EXTRACT(EPOCH FROM (date - NOW()))) ASC
                        LIMIT 1
                        """,
                        (f"%{t1}%", f"%{t1}%"),
                    )
                    r = cur.fetchone()
                    if r:
                        if r[0]:
                            return r[0]
                        if r[1]:
                            return f"https://www.covers.com/sports/game/{r[1]}"
    except Exception:
        pass

    return get_covers_sport_fallback_url(pick.get("sport"))


def get_underdog_sport_fallback_url(sport):
    sport_up = (sport or "NHL").strip().upper()
    if sport_up in ("NHL", "NBA", "NFL", "CFB", "MLB", "CBB", "WNBA", "UFC", "SOC"):
        return f"https://app.underdogfantasy.com/pick-em/higher-lower/all/{sport_up}"
    return "https://app.underdogfantasy.com/pick-em/higher-lower/all/NHL"


def build_alert_analysis_actions(pick, line, channel_name=None, is_live_betting_opportunity=False, is_live_in_play=False):
    mid = stable_alert_mid(pick, line)
    elements = []
    covers_url = resolve_covers_matchup_url(pick)

    norm_chan = (channel_name or "").strip().lstrip("#").lower()
    is_in_betsy_live = norm_chan in ("betsy-live", "c09p9r5n2s1", "c0c2jcdntlk")
    is_in_vsin_ai_sorted = norm_chan in (
        "vsin-nhl-ai-sorted",
        "vsin-ai-sorted",
        "vsin_ai_sorted",
        "player-props",
        "playerprops",
        "props",
        "c0c5krj2sgk",
    )

    _bbase = os.environ.get("BETSY_BASE_URL", "https://betsy.gpt-bet.com").rstrip("/")
    if is_in_vsin_ai_sorted or pick.get("underdog_url"):
        raw_url = pick.get("url") or f"{_bbase}/betsy/vsin/"
        base_no_hash = raw_url.split("#", 1)[0]
        argon_url = raw_url if "#" in raw_url else f"{base_no_hash}#handicap-conversation-section"

        underdog_url = pick.get("underdog_url")
        if not underdog_url:
            m_vsin = re.search(r"/vsin/(\d+)/analysis", base_no_hash)
            if m_vsin:
                underdog_url = f"{_bbase}/betsy/underdog-bet/{m_vsin.group(1)}/"
            else:
                underdog_url = get_underdog_sport_fallback_url(pick.get("sport"))

        elements.append({
            "type": "button",
            "text": {"type": "plain_text", "text": "💬 Open Model Analysis", "emoji": True},
            "url": argon_url,
            "action_id": f"view_analysis_argon_{mid}",
            "style": "primary",
        })
        elements.append({
            "type": "button",
            "text": {"type": "plain_text", "text": "🟠 Covers Matchup", "emoji": True},
            "url": covers_url,
            "action_id": f"open_covers_{mid}",
        })
        elements.append({
            "type": "button",
            "text": {"type": "plain_text", "text": "🐶 Add to Underdog", "emoji": True},
            "url": underdog_url,
            "action_id": f"open_underdog_{mid}",
        })
    elif is_live_in_play or is_live_betting_opportunity or is_in_betsy_live or pick.get("original_url"):
        raw_url = pick.get("url") or f"{_bbase}/betsy/"
        live_url = raw_url if "#" in raw_url else f"{raw_url}#live-in-play-section"

        elements.append({
            "type": "button",
            "text": {"type": "plain_text", "text": "💬 Open Live Analysis", "emoji": True},
            "url": live_url,
            "action_id": f"view_live_analysis_{mid}",
            "style": "primary",
        })
        elements.append({
            "type": "button",
            "text": {"type": "plain_text", "text": "🟠 Covers Matchup", "emoji": True},
            "url": covers_url,
            "action_id": f"open_covers_{mid}",
        })
        if pick.get("original_url"):
            orig_clean = re.sub(r"([?&])autorun=live(&?)", lambda m: m.group(1) if m.group(2) else "", pick["original_url"])
            orig_clean = orig_clean.replace("?&", "?").rstrip("?&")
            elements.append({
                "type": "button",
                "text": {"type": "plain_text", "text": "📖 Pregame Handicap", "emoji": True},
                "url": orig_clean,
                "action_id": f"read_original_{mid}",
            })
    else:
        if pick.get("url"):
            elements.append({
                "type": "button",
                "text": {"type": "plain_text", "text": "💬 Open Model Analysis", "emoji": True},
                "url": pick["url"],
                "action_id": f"view_analysis_{mid}",
                "style": "primary",
            })
        elements.append({
            "type": "button",
            "text": {"type": "plain_text", "text": "🟠 Covers Matchup", "emoji": True},
            "url": covers_url,
            "action_id": f"open_covers_{mid}",
        })

    _sp_up = (pick.get("sport") or "").strip().upper()
    _board_btn_url = pick.get("board_url") or (f"{_bbase}/betsy/?sport={_sp_up}" if _sp_up else f"{_bbase}/betsy/")
    _board_btn_label = f"📊 Full {_sp_up} Board" if _sp_up else "📊 Full Board"
    elements.append({
        "type": "button",
        "text": {"type": "plain_text", "text": _board_btn_label, "emoji": True},
        "url": _board_btn_url,
        "action_id": f"open_sport_board_{mid}",
    })

    # Only show "Post to #sport" clone button if we're diverting the alert to #betsy-knn for verification
    sport_str = (pick.get("sport") or "").upper()
    sport_chan_map = {
        "MLB": "mlb", "BASEBALL": "mlb",
        "TEN": "tennis", "TENNIS": "tennis", "ATP": "tennis", "WTA": "tennis",
        "CFB": "cfb", "NCAAF": "cfb", "NCAAFB": "cfb",
        "NFL": "nfl", "FOOTBALL": "nfl",
        "NHL": "hockey", "HOCKEY": "hockey",
        "NBA": "nba", "BASKETBALL": "nba",
        "WNBA": "wnba", "WNB": "wnba",
        "CBB": "cbb", "NCAAB": "cbb",
        "UFC": "ufc", "MMA": "ufc", "BOX": "ufc", "BOXING": "ufc",
        "CBA": "cbase", "CBASE": "cbase",
        "SOC": "worldcup", "SOCCER": "worldcup",
        "OLY": "olympics", "OLYMPICS": "olympics",
    }
    target_chan = sport_chan_map.get(sport_str)
    norm_chan = (channel_name or "").strip().lstrip("#").lower()
    is_in_betsy_knn = norm_chan in ("betsy-knn", "c02l4qt5ggz")

    if target_chan and is_in_betsy_knn:
        # Slack caps button `value` at 2000 chars. Long alert lines (AI summary + VSiN picks)
        # exceed this and cause invalid_blocks -> raw plain-text fallback. When too long,
        # omit the line; slack_listener rebuilds it from the original message text.
        btn_value = json.dumps({"target_channel": target_chan, "line": line, "mid": mid})
        if len(btn_value) > SLACK_BUTTON_VALUE_MAX:
            btn_value = json.dumps({"target_channel": target_chan, "from_message": True, "mid": mid})
        elements.append({
            "type": "button",
            "text": {"type": "plain_text", "text": f"📢 Post to #{target_chan}", "emoji": True},
            "action_id": f"clone_to_sport_{mid}",
            "value": btn_value,
        })
    return {
        "type": "actions",
        "elements": elements
    }


def build_expert_alert_blocks(expert_name, pick_text, game_time, mid, game_id, sport):
    clean_pick = strip_markdown_links(pick_text)
    blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "Expert Pick Alert 🚨",
                "emoji": True
            }
        },
        {
            "type": "section",
            "text": mrkdwn(f"*Expert Selection*:\n*Expert*: {expert_name}\n*Pick*: *{clean_pick}*")
        },
        {
            "type": "section",
            "fields": [
                field_mrkdwn(f"*Time:* {game_time}"),
                field_mrkdwn(f"*ID:* #{mid}")
            ]
        },
        build_pick_actions(clean_pick, mid, game_id, expert_name, sport),
        {"type": "divider"}
    ]
    return blocks[:50]


def build_alert_blocks(message, channel_name=None):
    title, lines = split_alert_message(message)
    count = len(lines)

    is_nhl_intermission_live_edge = bool(
        re.search(r"\b(?:nhl\s+intermission\s+live(?:\s+betting)?\s+edge)\b", message, re.IGNORECASE)
    )
    is_shot_quality_live_edge = bool(
        re.search(r"\b(?:shot\s*quality(?:\s*luck)?\s*(?:&|and)?\s*(?:starter\s+)?rotation\s*live(?:\s*betting)?\s*edge)\b", message, re.IGNORECASE)
    )
    is_tennis_signs_of_life = bool(
        re.search(r"tennis\s+live\s+edge\s*:\s*0-1\s+favorite\s+signs\s+of\s+life", message, re.IGNORECASE)
    )
    is_tennis_wlw_tank = bool(
        re.search(r"tennis\s+live\s+edge\s*:\s*unbreakable\s+s1\s+winner\s+tanking\s+set\s+2", message, re.IGNORECASE)
    )
    is_live_betting_opportunity = bool(
        is_nhl_intermission_live_edge
        or is_shot_quality_live_edge
        or is_tennis_signs_of_life
        or is_tennis_wlw_tank
        or re.search(r"\b(?:live\s*betting\s*opportunity)\b", message, re.IGNORECASE)
    )
    is_live_in_play = bool(
        re.search(r"\b(?:live\s*in-?play)\b|⚡", message, re.IGNORECASE)
    )
    is_chao_official_play = bool(
        re.search(r"dr\.\s*chao\s*official\s*play", message, re.IGNORECASE)
    )
    is_jd_official_play = bool(
        re.search(r"\b(?:jd|jonathan\s+davis)\s+official\s+play", message, re.IGNORECASE)
    )
    is_health_decision_tree = bool(
        not is_chao_official_play and re.search(r"\b(?:health\s*decision\s*tree)\b|🏥", message, re.IGNORECASE)
    )
    # 10+ Health Gap (H10 leaf) gets its own header so it stands out from other health trees
    is_health_gap_10 = bool(
        re.search(r"10\+\s*health\s*gap", message, re.IGNORECASE)
    )
    is_tennis_decision_tree = bool(
        re.search(r"\b(?:tennis\s*decision\s*tree)\b|🎾", message, re.IGNORECASE)
    )
    is_nba_alert = bool(
        re.search(r"\b(?:nba(?:\s*preseason)?(?:\s*alert|\s*decision\s*tree)?)\b|🏀", message, re.IGNORECASE)
    )
    is_pp_decision_tree = bool(
        re.search(r"\b(?:playerprops|pp)\b|🎯", message, re.IGNORECASE)
    )
    is_decision_tree = bool(
        re.search(r"\b(?:decision\s*tree|dt|leaf)\b|🌳|🌲", message, re.IGNORECASE)
    )
    is_manual_analysis = bool(
        re.search(r"\b(?:manual\s*analysis)\b|📢|📣", message, re.IGNORECASE)
    )
    is_soccer_alert = bool(
        re.search(r"\b(?:soccer\s*ml\s*alert|soccer\s*spread\s*alert|soccer\s*total\s*alert|soccer\s*alert)\b|⚽", message, re.IGNORECASE)
    )
    is_composite_score_alert = bool(
        re.search(r"\b(?:composite\s*score\s*alert)\b|⭐", message, re.IGNORECASE)
    )

    blocks = []
    if is_nhl_intermission_live_edge:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🎯 🏒 NHL Intermission Shot Quality & KNN Live Edge",
                "emoji": True,
            },
        })
    elif is_shot_quality_live_edge:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🎯 🏀 NBA Shot Quality Luck & Starter Rotation Edge",
                "emoji": True,
            },
        })
    elif is_tennis_signs_of_life:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🎯 🎾 Tennis Live Edge: 0-1 Favorite Signs of Life",
                "emoji": True,
            },
        })
    elif is_tennis_wlw_tank:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🎯 🎾 Tennis Live Edge: Unbreakable S1 Winner Tanking Set 2",
                "emoji": True,
            },
        })
    elif is_live_betting_opportunity:
        if re.search(r"\bNBA\b|🏀", message):
            opp_header = "⚡ 🏀 NBA Live Betting Opportunity"
        elif re.search(r"\b(?:TEN|TENNIS|ATP|WTA)\b|🎾", message, re.IGNORECASE):
            opp_header = "⚡ 🎾 Tennis Live Betting Opportunity"
        else:
            opp_header = "⚡ Live Betting Opportunity Alert"
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": opp_header,
                "emoji": True,
            },
        })
    elif is_live_in_play:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "⚡ Live In-Play Analysis",
                "emoji": True,
            },
        })
    elif is_chao_official_play:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🏥 Dr. Chao Official Play",
                "emoji": True,
            },
        })
    elif is_jd_official_play:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🏒 JD Official NHL Play",
                "emoji": True,
            },
        })
    elif is_health_gap_10:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🌳 🏥 10+ Health Gap Alert",
                "emoji": True,
            },
        })
    elif is_health_decision_tree:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🌳 🏥 Health Decision Tree Alert",
                "emoji": True,
            },
        })
    elif is_tennis_decision_tree:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🌳 🎾 Tennis Decision Tree Alert",
                "emoji": True,
            },
        })
    elif is_nba_alert:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🌳 🏀 NBA Alert",
                "emoji": True,
            },
        })
    elif is_pp_decision_tree:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🌳 🎯 Decision Tree Alert",
                "emoji": True,
            },
        })
    elif is_decision_tree:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🌲 Decision Tree Alert",
                "emoji": True,
            },
        })
    elif is_manual_analysis:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "📢 Manual Analysis",
                "emoji": True,
            },
        })
    elif is_soccer_alert:
        header_text = "⚽ Soccer Alert"
        if re.search(r"soccer\s*spread\s*alert", message, re.IGNORECASE):
            header_text = "⚽ Soccer Spread Alert"
        elif re.search(r"soccer\s*total\s*alert", message, re.IGNORECASE):
            header_text = "⚽ Soccer Total Alert"
        elif re.search(r"soccer\s*ml\s*alert", message, re.IGNORECASE):
            header_text = "⚽ Soccer ML Alert"
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": header_text,
                "emoji": True,
            },
        })
    elif is_composite_score_alert:
        blocks.append({
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "⭐ Composite Score Alert",
                "emoji": True,
            },
        })

    max_lines = min(count, 16)
    for index, line in enumerate(lines[:max_lines]):
        pick = parse_alert_line(line)
        if pick["instruction"]:
            card_text = format_alert_card_text(pick)
            card_section = {
                "type": "section",
                "text": mrkdwn(card_text),
            }
            blocks.append(card_section)

            # Average AI & Analysis block
            ai_score = pick.get("ai_score")
            super_ai_score = pick.get("super_ai_score")
            ai_summary = pick.get("ai_summary")
            if ai_score or super_ai_score or ai_summary:
                header_title = "*⚡ Live In-Play Analysis:*" if is_live_in_play else "*Average AI & Analysis:*"
                score_tag = f" {ai_score}" if ai_score else ""
                if super_ai_score:
                    score_tag += f" | *Super Grok/Fable:* {super_ai_score}"
                header_line = f"{header_title}{score_tag}"

                summary_text = (ai_summary or "").strip()
                full_analysis_text = f"{header_line}\n{summary_text}".strip() if summary_text else header_line

                # Slack Block Kit section text must not exceed 3,000 characters.
                # Chunk safely to stay within limits.
                chunk_size = 2800
                if len(full_analysis_text) <= 3000:
                    blocks.append({
                        "type": "section",
                        "text": mrkdwn(full_analysis_text)
                    })
                else:
                    blocks.append({
                        "type": "section",
                        "text": mrkdwn(full_analysis_text[:chunk_size])
                    })
                    rem = full_analysis_text[chunk_size:]
                    while rem:
                        chunk = rem[:chunk_size]
                        rem = rem[chunk_size:]
                        blocks.append({
                            "type": "section",
                            "text": mrkdwn(chunk)
                        })

            if pick.get("vsin"):
                vsin_text = format_vsin_picks_alert(pick["vsin"], url=pick.get("url", ""))
                blocks.append({
                    "type": "section",
                    "text": mrkdwn(f"*⚡ VSiN Picks:*\n{vsin_text}")
                })

            blocks.append(
                build_alert_analysis_actions(
                    pick,
                    line,
                    channel_name=channel_name,
                    is_live_betting_opportunity=is_live_betting_opportunity,
                    is_live_in_play=is_live_in_play,
                )
            )
            if is_nhl_intermission_live_edge or is_shot_quality_live_edge or ":live:" in line:
                blocks.append({
                    "type": "context",
                    "elements": [
                        mrkdwn(
                            ":live: *LIVE INTERMISSION / HALFTIME PLAY* • "
                            "<https://betsy.gpt-bet.com/betsy/live-shot-quality/glossary/#shot-quality-methodology|🎯 How Shot Quality (xG_adj & xFG) Works & Data Provenance> • "
                            "<https://betsy.gpt-bet.com/betsy/live-shot-quality/glossary/#nhl-intermission-decision-trees|🔒 Pro+ Live D-Tree & KNN Glossary> :live:"
                        )
                    ],
                })
        else:
            blocks.append({"type": "section", "text": mrkdwn(slack_escape(line))})

        if index < max_lines - 1:
            blocks.append({"type": "divider"})

    if count > max_lines:
        blocks.append({
            "type": "context",
            "elements": [mrkdwn(f"Showing first {max_lines} of {count} picks. Full text is in the message fallback.")],
        })

    return blocks[:50]



def build_chunked_mrkdwn_blocks(text, max_chunk=2600):
    chunks = []
    current_lines = []
    current_len = 0
    for line in (text or "").splitlines():
        line_len = len(line) + 1
        if current_lines and current_len + line_len > max_chunk:
            chunks.append("\n".join(current_lines))
            current_lines = [line]
            current_len = line_len
        else:
            current_lines.append(line)
            current_len += line_len
    if current_lines:
        chunks.append("\n".join(current_lines))
    return [{"type": "section", "text": {"type": "mrkdwn", "text": c[:2900]}} for c in chunks[:50]]


def _channel_cache_path() -> str:
    return os.path.join(os.path.dirname(os.path.realpath(__file__)), ".slack_channel_cache.json")


def _load_cached_channel_id(raw_channel: str):
    target = (raw_channel or "").lstrip("#").strip().lower()
    if not target:
        return None
    cpath = _channel_cache_path()
    if os.path.isfile(cpath):
        try:
            with open(cpath, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and data.get(target):
                return data[target]
        except Exception:
            pass
    return None


def _save_cached_channel_id(raw_channel: str, channel_id: str) -> None:
    target = (raw_channel or "").lstrip("#").strip().lower()
    if not target or not channel_id:
        return
    cpath = _channel_cache_path()
    data = {}
    if os.path.isfile(cpath):
        try:
            with open(cpath, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    data[target] = channel_id
    try:
        with open(cpath, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
    except Exception:
        pass


def _discover_and_join_channel(client, raw_channel: str):
    target = (raw_channel or "").lstrip("#").strip().lower()
    if not target:
        return None
    cached_cid = _load_cached_channel_id(target)
    if cached_cid:
        CHANNEL_ID_MAP[target] = cached_cid
        return cached_cid
    alias_set = {target}
    if target in {"propawinnabaego", "propawinnabago", "propaloooza", "propalooza"}:
        alias_set = {"propawinnabaego", "propawinnabago", "propaloooza", "propalooza"}
    elif target in {"betsy-watchfrog", "betsy_watchfrog", "watchfrog"}:
        alias_set = {"betsy-watchfrog", "betsy_watchfrog", "watchfrog"}
    elif target in {"goats", "goat", "sicscore", "sic", "sicsports", "sicpicks"}:
        alias_set = {"goats"}
    for types_str in ("public_channel,private_channel", "public_channel"):
        try:
            cursor = None
            for _ in range(5):
                kwargs = {"types": types_str, "limit": 1000, "exclude_archived": True}
                if cursor:
                    kwargs["cursor"] = cursor
                resp = client.conversations_list(**kwargs)
                for ch in resp.get("channels") or []:
                    ch_name = (ch.get("name") or "").lower()
                    if ch_name in alias_set:
                        cid = ch.get("id")
                        if cid:
                            try:
                                client.conversations_join(channel=cid)
                            except Exception:
                                pass
                            for al in alias_set:
                                CHANNEL_ID_MAP[al] = cid
                                _save_cached_channel_id(al, cid)
                            return cid
                cursor = (resp.get("response_metadata") or {}).get("next_cursor")
                if not cursor:
                    break
            break
        except SlackApiError as se:
            if se.response.get("error") == "missing_scope" and types_str != "public_channel":
                continue
            break
        except Exception:
            break
    if alias_set == {"goats"}:
        try:
            created = client.conversations_create(name="goats", is_private=True)
            cid = (created.get("channel") or {}).get("id")
            if cid:
                for al in ("goats", "goat", "sicscore", "sic", "sicsports", "sicpicks"):
                    CHANNEL_ID_MAP[al] = cid
                    _save_cached_channel_id(al, cid)
                return cid
        except Exception:
            pass
    return None


def chat_post_message(channel, text, blocks=None, thread_ts=None):
    if isinstance(channel, str) and not (channel.startswith("C") or channel.startswith("D") or channel.startswith("G")):
        cached_cid = _load_cached_channel_id(channel)
        if cached_cid:
            channel = cached_cid
    if not blocks and text and len(text) > 2600:
        blocks = build_chunked_mrkdwn_blocks(text)
    post_kwargs = {
        "channel": channel,
        "text": text[:1500] if (blocks and text and len(text) > 1500) else text,
    }
    if blocks:
        post_kwargs["blocks"] = blocks
    if thread_ts:
        post_kwargs["thread_ts"] = thread_ts
    try:
        resp = slack_client.chat_postMessage(**post_kwargs)
        if isinstance(channel, str) and not channel.startswith("C") and resp.get("channel"):
            _save_cached_channel_id(channel, resp["channel"])
        return resp
    except SlackApiError as e:
        if blocks and e.response.get("error") in BLOCK_FALLBACK_ERRORS:
            print(f"Block Kit post failed ({describe_slack_error(e)}); retrying as plain text.")
            post_kwargs.pop("blocks", None)
            return slack_client.chat_postMessage(**post_kwargs)
        if e.response.get("error") in ("channel_not_found", "not_in_channel"):
            bare_name = str(channel or "").lstrip("#").strip()
            discovered_id = _discover_and_join_channel(slack_client, bare_name)
            if discovered_id:
                post_kwargs["channel"] = discovered_id
                try:
                    return slack_client.chat_postMessage(**post_kwargs)
                except SlackApiError:
                    pass
            for env_names in (
                OPENAI_SLACK_TOKEN_ENVS,
                GEMINI_SLACK_TOKEN_ENVS,
                CLAUDE_SLACK_TOKEN_ENVS,
                ("SLACK_READ_TOKEN",),
            ):
                alt_tok, _ = first_env_value(env_names)
                if alt_tok and alt_tok != getattr(slack_client, "token", None):
                    alt_client = WebClient(token=alt_tok)
                    alt_id = _discover_and_join_channel(alt_client, bare_name)
                    cand_channels = [alt_id] if alt_id else [f"#{bare_name}", bare_name]
                    for cand_ch in cand_channels:
                        if not cand_ch:
                            continue
                        post_kwargs["channel"] = cand_ch
                        try:
                            resp = alt_client.chat_postMessage(**post_kwargs)
                            if resp.get("channel"):
                                _save_cached_channel_id(bare_name, resp["channel"])
                            return resp
                        except SlackApiError:
                            continue
        raise


def upload_text_snippet(channel, text, thread_ts=None, title=None, fallback_blocks=None):
    """
    Uploads `text` as a collapsible Slack plain-text snippet (`files_upload_v2` with `snippet_type="text"`).
    Tries the active `slack_client` first, then any candidate Slack tokens with `files:write`.
    If no token has `files:write`, falls back to posting a single consolidated Block Kit message.
    """
    import time as _time

    snippet_title = title or "Analysis"
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", snippet_title).strip("_").lower() or "analysis"
    filename = slug if slug.endswith((".md", ".txt")) else f"{slug[:60]}.md"
    clients_to_try = [slack_client]
    for env_key in (
        "SLACK_SNIPPET_TOKEN",
        "GEMINI_SLACK_TOKEN",
        "SLACK_GEMINI_TOKEN",
        "PICKALERTS_SLACK_TOKEN",
        "OPENAI_SLACK_TOKEN",
        "SLACK_BOT_TOKEN",
        "SLACK_API_TOKEN",
        "SLACK_API_KEY",
    ):
        tok = os.getenv(env_key)
        if tok:
            clients_to_try.append(WebClient(token=tok))

    def _extract_share_ts(f_obj):
        shares = (f_obj or {}).get("shares") or {}
        for share_group in (shares.get("public") or {}, shares.get("private") or {}):
            if channel in share_group and share_group[channel]:
                return share_group[channel][0].get("ts")
            for ch_shares in share_group.values():
                if ch_shares and isinstance(ch_shares, list) and ch_shares[0].get("ts"):
                    return ch_shares[0].get("ts")
        return None

    last_err = None
    seen_tokens = set()
    for client in clients_to_try:
        if client is None:
            continue
        tok = getattr(client, "token", None)
        if tok in seen_tokens:
            continue
        seen_tokens.add(tok)
        try:
            upload_kwargs = {
                "channel": channel,
                "content": text,
                "filename": filename,
                "title": snippet_title,
                "snippet_type": "text",
            }
            if thread_ts:
                upload_kwargs["thread_ts"] = str(thread_ts)
            resp = client.files_upload_v2(**upload_kwargs)
            file_obj = (resp.get("files") or [resp.get("file") or {}])[0]
            ts = _extract_share_ts(file_obj)
            file_id = (file_obj or {}).get("id")
            if not ts and file_id:
                for _ in range(6):
                    _time.sleep(0.8)
                    try:
                        info_resp = client.files_info(file=file_id)
                        ts = _extract_share_ts(info_resp.get("file") or {})
                        if ts:
                            break
                    except Exception:
                        break
            if not ts and file_id and not thread_ts:
                try:
                    hist = client.conversations_history(channel=channel, limit=5)
                    for msg in (hist.get("messages") or []):
                        m_files = msg.get("files") or []
                        if any((mf or {}).get("id") == file_id for mf in m_files):
                            ts = msg.get("ts")
                            if ts:
                                break
                except Exception:
                    pass
            return {"ok": True, "ts": ts or str(thread_ts or ""), "channel": channel, "snippet": True}
        except SlackApiError as e:
            last_err = e
            if e.response.get("error") == "missing_scope":
                continue
            break

    print(
        f"[post_slack] Note: Slack token lacks 'files:write' scope for text snippet upload "
        f"({describe_slack_error(last_err) if last_err else 'missing_scope'}); "
        f"falling back to single consolidated message in {channel}."
    )
    return chat_post_message(channel=channel, text=text, blocks=fallback_blocks, thread_ts=thread_ts)


def chat_update_message(channel, ts, text, blocks=None):
    if not blocks and text and len(text) > 2600:
        blocks = build_chunked_mrkdwn_blocks(text)
    update_kwargs = {
        "channel": channel,
        "ts": str(ts),
        "text": text[:1500] if (blocks and text and len(text) > 1500) else text,
        "blocks": blocks if blocks else [],
    }
    try:
        return slack_client.chat_update(**update_kwargs)
    except SlackApiError as e:
        if blocks and e.response.get("error") in BLOCK_FALLBACK_ERRORS:
            print(f"Block Kit update failed ({describe_slack_error(e)}); retrying as plain text.")
            update_kwargs["blocks"] = []
            return slack_client.chat_update(**update_kwargs)
        raise


def chat_delete_message(channel, ts):
    target_channel = channel
    if target_channel.startswith("#"):
        discovered_id = _discover_and_join_channel(slack_client, target_channel)
        if discovered_id:
            target_channel = discovered_id
    try:
        return slack_client.chat_delete(channel=target_channel, ts=str(ts))
    except SlackApiError as e:
        if e.response.get("error") in ("channel_not_found", "not_in_channel"):
            discovered_id = _discover_and_join_channel(slack_client, channel)
            if discovered_id:
                return slack_client.chat_delete(channel=discovered_id, ts=str(ts))
        raise


def print_dry_run_blocks(blocks):
    if blocks:
        print("[dry-run] Block Kit payload:")
        print(json.dumps(blocks, indent=2))


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def main(argv=None):
    global slack_client, TOKEN_SOURCE
    load_dotenv(os.path.join(REPO_DIR, ".env"))
    load_dotenv(os.path.join(REPO_DIR, ".env.local"))
    load_dotenv(os.path.join(REPO_DIR, "env.txt"))

    parser = argparse.ArgumentParser(description='Post a message to Slack')
    parser.add_argument('message',   nargs='?', default='', help='Message text to post')
    parser.add_argument('channel',   nargs='?', default=None,
                        help='Channel name (default: None, falls back to ENV or ai-service-plays)')
    parser.add_argument('-c', '--channel', dest='channel_flag', type=str, default=None,
                        help='Explicit channel name flag')
    parser.add_argument('--reply-to', type=str, default=None, metavar='MSG_TS',
                        help='Slack message ts (timestamp) to reply to in a thread')
    parser.add_argument('--update-ts', type=str, default=None, metavar='MSG_TS',
                        help='Slack message ts (timestamp) to edit/update in place')
    parser.add_argument('--delete-ts', type=str, default=None, metavar='MSG_TS',
                        help='Slack message ts (timestamp) to delete from the channel')
    parser.add_argument('--score',   type=float, default=None,
                        help='Gemini score for emoji reaction (>=7.5: thumbsup, <=2.5: thumbsdown)')
    parser.add_argument('--result', type=str, default="0",
                        help='for end of day tracking: 1 = win, -1 = loss')
    parser.add_argument('--update-score-db-openai', action='store_true', help='Update the database with the new score for OpenAI')
    parser.add_argument('--update-score-db-gemini', action='store_true', help='Update the database with the new score for Gemini')
    parser.add_argument('--update-score-db-claude', action='store_true', help='Update the database with the new score for Claude')
    parser.add_argument('--update-score-db-grok', action='store_true', help='Update the database with the new score for Grok')
    parser.add_argument('--update-score-db-kimi', action='store_true', help='Update the database with the new score for Kimi')
    parser.add_argument('--update-score-db-gpt-oss', '--update-score-db-gptoss', action='store_true', help='Update the database with the new score for GPT-OSS')
    parser.add_argument('--slack-provider', choices=('pickalerts', 'openai', 'gemini', 'claude', 'grok', 'kimi', 'gpt_oss', 'gpt-oss'), default='pickalerts',
                        help='Slack token identity to use for this post/reaction')
    parser.add_argument('--alert', action='store_true', help='Post the message with an experimental Block Kit alert layout')
    parser.add_argument('--snippet', action='store_true', help='Upload the message as a single collapsible Slack text snippet instead of multiple messages')
    parser.add_argument('--snippet-title', type=str, default=None, help='Title for the Slack text snippet when --snippet is used')
    parser.add_argument('--force-service-plays', action='store_true', default=False, help='Bypass #ai-service-plays capper allowlist filter')
    parser.add_argument('--dry-run', action='store_true', default=False, help='Print what would be posted without actually posting')

    # Custom Expert Pick blocks arguments
    parser.add_argument('--expert-name', type=str, default=None, help='Expert name for custom Block Kit pick card')
    parser.add_argument('--pick-text', type=str, default=None, help='Pick text for custom Block Kit pick card')
    parser.add_argument('--game-time', type=str, default=None, help='Game start time for custom Block Kit pick card')
    parser.add_argument('--mid', type=str, default=None, help='Unique database ID for this pick')
    parser.add_argument('--game-id', type=str, default=None, help='Game ID from VSiN')
    parser.add_argument('--sport', type=str, default=None, help='Sport slug')

    args = parser.parse_args(argv)

    message        = args.message.strip().replace("\\n", "\n")
    reply_to_ts    = args.reply_to
    slack_channel_id = os.getenv("SLACK_CHANNEL_ID")
    override_channel = os.getenv("SLACK_CHANNEL_OVERRIDE")

    explicit_channel = args.channel_flag or args.channel
    if explicit_channel:
        channel_name = explicit_channel
    elif override_channel and not (reply_to_ts and slack_channel_id):
        print(f"SLACK_CHANNEL_OVERRIDE is active. Redirecting channel to '{override_channel}'")
        channel_name = override_channel
    elif slack_channel_id:
        channel_name = slack_channel_id
    else:
        channel_name = 'ai-service-plays'

    reaction_score = args.score
    if reaction_score is not None:
        reaction_score = round_reaction_score(reaction_score)
    dry_run        = args.dry_run

    # Build blocks based on args
    if args.expert_name and args.pick_text and args.game_time and args.mid:
        blocks = build_expert_alert_blocks(
            args.expert_name, args.pick_text, args.game_time, args.mid, args.game_id or "", args.sport or "MAJOR"
        )
    else:
        is_alert_msg = args.alert or (message and any(message.startswith(p) for p in (
            "🌳", "🌲", "🏥", "🎯", "🏀", "🏒", "⭐", ":live:", "⚡", "LIVE BETTING OPPORTUNITY", "LIVE IN-PLAY",
            "NHL INTERMISSION LIVE EDGE", "SHOT QUALITY & ROTATION LIVE EDGE",
            "NBA ALERT", "NBA PRESEASON ALERT", "DECISION TREE ALERT", "HEALTH DECISION TREE ALERT", "COMPOSITE SCORE ALERT", "📢 MANUAL ANALYSIS", "MANUAL ANALYSIS",
            "30 MIN WARNING", "20 MIN WARNING", ":moneybag:", "MORNING REPORT",
            "⚽", "SOCCER ML ALERT", "SOCCER SPREAD ALERT", "SOCCER TOTAL ALERT"
        )))
        blocks = build_alert_blocks(message, channel_name=channel_name) if is_alert_msg and message else None

    TOKEN, TOKEN_SOURCE = resolve_slack_token(args)
    if dry_run:
        print(f"[dry-run] Slack token source: {TOKEN_SOURCE}")
    elif not TOKEN:
        print(
            "Error: Slack token is not set. Add PICKALERTS_SLACK_TOKEN, "
            "OPENAI_SLACK_TOKEN, GEMINI_SLACK_TOKEN, or CLAUDE_SLACK_TOKEN to .env."
        )
        sys.exit(1)
    slack_client = WebClient(token=TOKEN or "dry-run-token")

    if not message and not blocks and not getattr(args, "delete_ts", None) and int(args.result) not in (1, -1) and args.score is None:
        print('Error: Message is empty. Nothing to send.')
        sys.exit(0)

    # Resolve channel ID or name for Slack API
    clean_channel = channel_name.lstrip('#') if channel_name else 'ai-service-plays'
    if clean_channel.startswith("C") or clean_channel.startswith("D") or clean_channel.startswith("G"):
        resolved_channel = clean_channel
    else:
        resolved_channel = CHANNEL_ID_MAP.get(clean_channel, f"#{clean_channel}")

    # Enforce #ai-service-plays (C0AKB9QPHJ8) capper allowlist on top-level service play posts
    if (
        resolved_channel == CHANNEL_ID_MAP.get("ai-service-plays", "C0AKB9QPHJ8")
        and not reply_to_ts
        and not getattr(args, "update_ts", None)
        and not args.alert
        and not getattr(args, "force_service_plays", False)
        and int(args.result) == 0
        and args.score is None
    ):
        try:
            if REPO_DIR not in sys.path:
                sys.path.insert(0, REPO_DIR)
            from service_plays_filter import is_message_allowed_for_ai_service_plays
            if not is_message_allowed_for_ai_service_plays(message, expert_name=args.expert_name):
                print(
                    f"[post_slack] Paused #ai-service-plays post (not an allowed capper): "
                    f"{(args.expert_name or message[:80]).strip()!r}"
                )
                return
        except Exception as filt_exc:
            print(f"[post_slack] Warning checking service_plays_filter: {filt_exc}")

    try:
        if getattr(args, "delete_ts", None):
            del_ts = args.delete_ts
            if dry_run:
                print(f"[dry-run] Would delete message at ts {del_ts} in channel {channel_name}.")
            else:
                chat_delete_message(channel=resolved_channel, ts=del_ts)
                print(f"Message successfully deleted from {channel_name} at ts {del_ts}.")
            return
        if getattr(args, "update_ts", None):
            update_ts = args.update_ts
            if dry_run:
                print(f"[dry-run] Would update message at ts {update_ts} in channel {channel_name}:\n{message[:100]}...")
                print_dry_run_blocks(blocks)
            else:
                response = chat_update_message(
                    channel=resolved_channel,
                    ts=update_ts,
                    text=message,
                    blocks=blocks,
                )
                print(f"Message successfully updated in {channel_name} at ts {response.get('ts') or update_ts}.")
        elif reply_to_ts:
            
            # Thread mode — post Gemini analysis as a thread under the pick msg
            if message:
                if dry_run:
                    mode_str = "text snippet" if getattr(args, "snippet", False) else "thread reply"
                    print(f"[dry-run] Would post {mode_str} under message {reply_to_ts} in channel {channel_name}:\n{message[:100]}...")
                    print_dry_run_blocks(blocks)
                    resolved_channel = "dry-run-channel"
                else:
                    if getattr(args, "snippet", False):
                        response = upload_text_snippet(
                            channel=resolved_channel,
                            text=message,
                            thread_ts=reply_to_ts,
                            title=getattr(args, "snippet_title", None),
                            fallback_blocks=blocks,
                        )
                    else:
                        response = chat_post_message(
                            channel=resolved_channel,
                            text=message,
                            blocks=blocks,
                            thread_ts=reply_to_ts,
                        )
                    print(f"Thread posted under message {reply_to_ts} in channel {channel_name} at ts {response.get('ts')}.")
                    resolved_channel = response["channel"]

            # Reactions on the original pick message
            if reaction_score is not None:
                rounded_score = round_reaction_score(reaction_score)
                num_emoji = NUMBER_EMOJI.get(rounded_score)
                if num_emoji:
                    if dry_run:
                        print(f"[dry-run] Would add reaction :{num_emoji}: to {reply_to_ts}")
                    else:
                        add_reaction(resolved_channel, num_emoji, reply_to_ts, "number")
                else:
                    print(f"No exact score reaction emoji configured for {rounded_score}; skipping number reaction.")

                if dry_run:
                    if reaction_score >= 7.5:
                        print(f"[dry-run] Would add reaction :thumbsup: to {reply_to_ts}")
                    elif reaction_score <= 2.5:
                        print(f"[dry-run] Would add reaction :thumbsdown: to {reply_to_ts}")
                else:
                    if reaction_score >= 7.5:
                        add_reaction(resolved_channel, "thumbsup", reply_to_ts, "thumb")
                    elif reaction_score <= 2.5:
                        add_reaction(resolved_channel, "thumbsdown", reply_to_ts, "thumb")
                        
                print(f'Processed reactions for score: {reaction_score} (mapped to {rounded_score})')

            # Win/loss result reaction on original pick message — independent of score
            result = int(args.result)
            if result in (1, -1):
                result_emoji = "white_check_mark" if result == 1 else "x"
                if dry_run:
                    print(f"[dry-run] Would add result reaction :{result_emoji}: to {reply_to_ts}")
                else:
                    add_reaction(resolved_channel, result_emoji, reply_to_ts, "result")

            # DB update
            db_updates = []
            if args.update_score_db_openai:
                db_updates.append(("score_openai", "prediction_openai_text", "OpenAI"))
            if args.update_score_db_gemini:
                db_updates.append(("score_gemini", "prediction_gemini_text", "Gemini"))
            if args.update_score_db_claude:
                db_updates.append(("score_claude", "prediction_claude_text", "Claude"))
            if args.update_score_db_grok:
                db_updates.append(("score_grok", "prediction_grok_text", "Grok"))
            if args.update_score_db_kimi:
                db_updates.append(("score_kimi", "prediction_kimi_text", "Kimi"))
            if getattr(args, "update_score_db_gpt_oss", False):
                db_updates.append(("score_gpt_oss", "prediction_gpt_oss_text", "GPT-OSS 120B"))
                db_updates.append(("gpt_oss_score", "gpt_oss_text", "GPT-OSS 120B"))
            

            for score_col, text_col, label in db_updates:
                if dry_run:
                    print(
                        f"[dry-run] Would update temp.picks SET {score_col} = {reaction_score}, "
                        f"{text_col} = <{len(message)} chars> WHERE slack_message_id = {reply_to_ts};"
                    )
                else:
                    update_pick_analysis_db(score_col, text_col, reaction_score, message, reply_to_ts)
                    print(
                        f"Updated DB temp.picks with {label} score/text for slack_message_id {reply_to_ts}"
                    )

        else:
            # Normal mode — post to the specified channel
            if dry_run:
                mode_str = "text snippet" if getattr(args, "snippet", False) else "message"
                print(f"[dry-run] Would post {mode_str} to {channel_name}:\n{message[:100]}...")
                print_dry_run_blocks(blocks)
                ts = "dry-run-ts"
                resolved_channel = "dry-run-channel"
            else:
                if getattr(args, "snippet", False):
                    response = upload_text_snippet(
                        channel=resolved_channel,
                        text=message,
                        thread_ts=None,
                        title=getattr(args, "snippet_title", None),
                        fallback_blocks=blocks,
                    )
                else:
                    response = chat_post_message(
                        channel=resolved_channel,
                        text=message,
                        blocks=blocks,
                    )
                ts = response["ts"]
                resolved_channel = response["channel"]
                print(f"Message successfully posted to {channel_name} at ts {ts}.")

                # Save channel_name:ts for downstream thread replies
                ts_filename = f'slack-msg-ts-{channel_name}.txt'
                with open(ts_filename, 'w') as f:
                    f.write(f'{channel_name}:{ts}')
                print(f'Saved {ts_filename}: {channel_name}:{ts}')
                with open('slack-msg-ts.txt', 'w') as f:
                    f.write(f'{channel_name}:{ts}')
                print(f'Saved slack-msg-ts.txt: {channel_name}:{ts}')

            # Add reactions to the initial post if score is provided
            if reaction_score is not None:
                rounded_score = round_reaction_score(reaction_score)
                num_emoji = NUMBER_EMOJI.get(rounded_score)
                if num_emoji:
                    if dry_run:
                        print(f"[dry-run] Would add reaction :{num_emoji}: to {ts}")
                    else:
                        add_reaction(resolved_channel, num_emoji, ts, "number")
                else:
                    print(f"No exact score reaction emoji configured for {rounded_score}; skipping number reaction.")

                if dry_run:
                    if reaction_score >= 7.5:
                        print(f"[dry-run] Would add reaction :thumbsup: to {ts}")
                    elif reaction_score <= 2.5:
                        print(f"[dry-run] Would add reaction :thumbsdown: to {ts}")
                else:
                    if reaction_score >= 7.5:
                        add_reaction(resolved_channel, "thumbsup", ts, "thumb")
                    elif reaction_score <= 2.5:
                        add_reaction(resolved_channel, "thumbsdown", ts, "thumb")

                print(f'Processed reactions for score: {reaction_score} (mapped to {rounded_score})')

            # Win/loss result reaction — independent of score
            result = int(args.result)
            if result in (1, -1):
                result_emoji = "white_check_mark" if result == 1 else "x"
                if dry_run:
                    print(f"[dry-run] Would add result reaction :{result_emoji}: to {ts}")
                else:
                    add_reaction(resolved_channel, result_emoji, ts, "result")

            # Live alert reaction (:live:) at the bottom of the message
            if message and (
                ":live:" in message
                or re.search(r"\b(?:nhl\s+intermission\s+live(?:\s+betting)?\s+edge|shot\s+quality(?:\s+luck)?\s*(?:&|and)?\s*(?:starter\s+)?rotation\s+live(?:\s+betting)?\s+edge)\b", message, re.IGNORECASE)
            ):
                if dry_run:
                    print(f"[dry-run] Would add live reaction :live: to {ts}")
                else:
                    add_reaction(resolved_channel, "live", ts, "live")

    except SlackApiError as e:
        print(f"Error posting message: {describe_slack_error(e)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
