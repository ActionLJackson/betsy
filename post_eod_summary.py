#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import gzip
import datetime as dt
from datetime import datetime
import hashlib
import json
import re
import urllib.parse
import argparse
import psycopg2
from bs4 import BeautifulSoup
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

# Configuration
SLACK_TOKEN = (
    os.getenv("SLACK_API_KEY")
    or os.getenv("SLACK_BOT_TOKEN")
    or "xoxb-624891322981-11327940913696-04UKU7L7QyLW9V1S04emgzT4"
)
DEFAULT_CHANNEL = "betsy-knn"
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
    "betsy": "CJ6HJ8GAD",
}
BLOCK_FALLBACK_ERRORS = {"invalid_blocks", "invalid_arguments"}

SPORT_EMOJIS = {
    "MLB": "⚾ MLB",
    "NBA": "🏀 NBA",
    "WNBA": "🏀 WNBA",
    "WNB": "🏀 WNBA",
    "CBB": "🏀 CBB",
    "CFB": "🏈 CFB",
    "NFL": "🏈 NFL",
    "NHL": "🏒 NHL",
    "UFC": "🥊 UFC",
    "TEN": "🎾 TEN",
    "SOC": "⚽ SOC",
    "CBA": "⚾ CBASE",
    "CBASE": "⚾ CBASE",
}


def slack_escape(value):
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def block_text(text_type, text, limit=3000):
    return {
        "type": text_type,
        "text": str(text)[:limit],
    }


def mrkdwn(text, limit=3000):
    return block_text("mrkdwn", text, limit)


def field_mrkdwn(text):
    return block_text("mrkdwn", text, 2000)


def resolve_channel(channel):
    if channel in CHANNEL_ID_MAP:
        return CHANNEL_ID_MAP[channel]
    if channel.startswith(("#", "C", "G")):
        return channel
    return f"#{channel}"


def describe_slack_error(error):
    response = getattr(error, "response", {}) or {}
    error_code = response.get("error", "unknown_error")
    metadata = response.get("response_metadata", {}) or {}
    messages = metadata.get("messages") or []
    if messages:
        return f"{error_code}: {'; '.join(messages)}"
    return error_code


def extract_sport_from_gameid(gameid):
    if not gameid:
        return None
    match = re.search(r"\d{8}([A-Za-z]+)", str(gameid))
    if not match:
        match = re.search(r"([A-Za-z]+)", str(gameid))
    return match.group(1).upper() if match else None


def score_value(value):
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def score_display(value):
    value = score_value(value)
    return "-" if value is None else f"{value:.1f}"


def score_at_least(pick, name, threshold):
    value = score_value(pick.get(name))
    return value is not None and value >= threshold


def result_icon(result):
    if result is True:
        return "✅"
    if result is False:
        return "❌"
    return "⏳"

def extract_picks_from_html(file_path):
    """Parses vsin html.gz pick file to retrieve expert name and pick text for joining."""
    if not os.path.exists(file_path):
        print(f"Warning: HTML file not found: {file_path}")
        return {}

    try:
        with gzip.open(file_path, 'rb') as fp:
            html_content = fp.read()
    except Exception as e:
        print(f"Error reading {file_path}: {e}")
        return {}

    soup = BeautifulSoup(html_content, 'html.parser')
    extracted_data = {}

    for pick_a_tag in soup.find_all('a', href=lambda href: href and 'gameid=' in href):
        href = pick_a_tag['href']
        parsed_url = urllib.parse.urlparse(href)
        query_params = urllib.parse.parse_qs(parsed_url.query)
        gameid = query_params.get('gameid', [''])[0]
        pick_text = pick_a_tag.get_text(strip=True)

        expert_a_tag = pick_a_tag.find_previous('a', href=lambda h: h and 'vsinexpertid=' in h)
        expert_name = expert_a_tag.get_text(strip=True) if expert_a_tag else "Unknown Expert"

        if gameid and pick_text:
            outcome = None
            tr_row = pick_a_tag.find_parent('tr', class_='double-border')
            if tr_row:
                result_div = tr_row.find('div', class_='box_highlight_for')
                if result_div:
                    result_text = result_div.get_text(strip=True).upper()
                    if 'WIN' in result_text:
                        outcome = True
                    elif 'LOSS' in result_text:
                        outcome = False

            # Build unique ID using hashing logic from monitor_dk_init_picks_ai.py
            composite = '{}{}{}'.format(gameid, expert_name, pick_text)
            midd = hashlib.md5(composite.encode('utf-8')).hexdigest()
            midd = "".join(c for c in midd if c.isdigit())[:7]
            try:
                extracted_data[int(midd)] = {
                    'mid': int(midd),
                    'expert': expert_name,
                    'pick': pick_text,
                    'gameid': gameid,
                    'sport': extract_sport_from_gameid(gameid),
                    'outcome': outcome,
                }
            except ValueError:
                pass

    return extracted_data

def format_record(wins, losses):
    return f"{wins}-{losses}"

def format_pct(wins, losses):
    total = wins + losses
    if total == 0:
        return "0.0%"
    return f"{(wins / total) * 100:.1f}%"

def format_summary_record(wins, losses, pending):
    record = format_record(wins, losses)
    pct = format_pct(wins, losses)
    return f"{record} ({pct})" + (f", {pending} pend" if pending else "")

def get_stats_row(picks, condition):
    wins = 0
    losses = 0
    pending = 0
    for p in picks:
        if condition(p):
            if p['result'] is True:
                wins += 1
            elif p['result'] is False:
                losses += 1
            else:
                pending += 1
    total = wins + losses + pending
    return wins, losses, pending, total


def fetch_db_picks(cursor, target_date_str):
    query = """
        SELECT mid, result, score_openai, score_gemini, average_score, vsingameid, sport, expert_name, slack_message_id
        FROM temp.picks
        WHERE created_at::date = %s
    """
    cursor.execute(query, (target_date_str,))
    rows = cursor.fetchall()
    db_picks = {}
    for row in rows:
        mid, result, score_openai, score_gemini, average_score, vsingameid, sport, expert_name, slack_message_id = row
        db_picks[mid] = {
            'mid': mid,
            'result': result,
            'score_openai': score_value(score_openai),
            'score_gemini': score_value(score_gemini),
            'average_score': score_value(average_score),
            'vsingameid': vsingameid,
            'sport': sport.upper() if sport else extract_sport_from_gameid(vsingameid),
            'expert': expert_name,
            'slack_message_id': slack_message_id,
        }
    return db_picks


def merge_picks(html_picks, db_picks):
    merged = []
    for mid, html_pick in sorted(html_picks.items(), key=lambda item: (item[1].get('sport') or '', item[1].get('expert') or '', item[1].get('pick') or '')):
        db_pick = db_picks.get(mid, {})
        result = db_pick.get('result')
        if result is None:
            result = html_pick.get('outcome')

        average_score = db_pick.get('average_score')
        openai_score = db_pick.get('score_openai')
        gemini_score = db_pick.get('score_gemini')
        if average_score is None:
            scores = [score for score in (openai_score, gemini_score) if score is not None]
            average_score = sum(scores) / len(scores) if scores else None

        merged.append({
            'mid': mid,
            'result': result,
            'score_openai': openai_score,
            'score_gemini': gemini_score,
            'average_score': average_score,
            'vsingameid': db_pick.get('vsingameid') or html_pick.get('gameid'),
            'sport': (db_pick.get('sport') or html_pick.get('sport') or 'UNK').upper(),
            'expert': db_pick.get('expert') or html_pick.get('expert') or 'Unknown Expert',
            'pick': html_pick.get('pick') or 'Unknown Pick',
            'slack_message_id': db_pick.get('slack_message_id'),
        })

    if merged:
        return merged

    # If the HTML file is missing, still provide a sparse DB-only fallback.
    for mid, db_pick in sorted(db_picks.items()):
        if not db_pick.get('sport'):
            continue
        merged.append({
            'mid': mid,
            'result': db_pick.get('result'),
            'score_openai': db_pick.get('score_openai'),
            'score_gemini': db_pick.get('score_gemini'),
            'average_score': db_pick.get('average_score'),
            'vsingameid': db_pick.get('vsingameid'),
            'sport': db_pick.get('sport'),
            'expert': db_pick.get('expert') or 'Unknown Expert',
            'pick': 'Unknown Pick',
            'slack_message_id': db_pick.get('slack_message_id'),
        })
    return merged


def build_summary_model(picks, target_date_str, html_count, db_count):
    graded_w, graded_l, pending, total = get_stats_row(picks, lambda p: True)
    ai_scored = sum(
        1 for pick in picks
        if any(score_value(pick.get(name)) is not None for name in ('score_openai', 'score_gemini', 'average_score'))
    )
    double_good = [p for p in picks if score_at_least(p, 'score_openai', 5.5) and score_at_least(p, 'score_gemini', 5.5)]
    strong_avg = [p for p in picks if score_at_least(p, 'average_score', 7.5)]

    sports_map = {}
    for pick in picks:
        sports_map.setdefault(pick['sport'], []).append(pick)

    experts_map = {}
    for pick in picks:
        experts_map.setdefault(pick['expert'], []).append(pick)

    return {
        'date': target_date_str,
        'picks': picks,
        'html_count': html_count,
        'db_count': db_count,
        'overall': {
            'wins': graded_w,
            'losses': graded_l,
            'pending': pending,
            'total': total,
            'ai_scored': ai_scored,
            'double_good': len(double_good),
            'strong_avg': len(strong_avg),
        },
        'sports_map': sports_map,
        'experts_map': experts_map,
        'double_good': double_good,
        'strong_avg': strong_avg,
    }


def build_summary_text(summary):
    overall = summary['overall']
    double_w, double_l, double_p, _ = get_stats_row(summary['double_good'], lambda x: True)
    strong_w, strong_l, strong_p, _ = get_stats_row(summary['strong_avg'], lambda x: True)
    lines = [
        f"*Betsy End of Day Summary: {summary['date']}*",
        f"Catalog: {summary['html_count']} HTML picks, {summary['db_count']} DB rows",
        f"Overall: {format_summary_record(overall['wins'], overall['losses'], overall['pending'])}",
        f"AI scored: {overall['ai_scored']}/{overall['total']} | Double thumbs: {overall['double_good']} ({format_summary_record(double_w, double_l, double_p)}) | Avg >= 7.5: {overall['strong_avg']} ({format_summary_record(strong_w, strong_l, strong_p)})",
        "",
        "*Sports*",
    ]

    for sport in sorted(summary['sports_map'].keys()):
        picks = summary['sports_map'][sport]
        w, l, p, _ = get_stats_row(picks, lambda x: True)
        ai_count = sum(
            1 for pick in picks
            if any(score_value(pick.get(name)) is not None for name in ('score_openai', 'score_gemini', 'average_score'))
        )
        lines.append(f"{SPORT_EMOJIS.get(sport, sport)}: {format_summary_record(w, l, p)} | AI scored {ai_count}/{len(picks)}")

    lines.append("")
    lines.append("*Expert Results*")
    for expert, picks in sorted(summary['experts_map'].items(), key=lambda item: (-len(item[1]), item[0]))[:12]:
        w, l, p, _ = get_stats_row(picks, lambda x: True)
        lines.append(f"{expert}: {format_summary_record(w, l, p)}")

    lines.append("")
    lines.append(f"*Double Thumbsup Games (Both >= 5.5)* ({format_summary_record(double_w, double_l, double_p)})")
    if summary['double_good']:
        for pick in summary['double_good'][:12]:
            lines.append(
                f"{result_icon(pick['result'])} [{pick['sport']}] {pick['expert']} -- {pick['pick']} "
                f"(OpenAI {score_display(pick['score_openai'])}, Gemini {score_display(pick['score_gemini'])}, Avg {score_display(pick['average_score'])})"
            )
    else:
        lines.append("No double thumbsup games >= 5.5 today.")

    lines.append("")
    lines.append(f"*Avg >= 7.5 Games* ({format_summary_record(strong_w, strong_l, strong_p)})")
    if summary['strong_avg']:
        for pick in summary['strong_avg'][:12]:
            lines.append(
                f"{result_icon(pick['result'])} [{pick['sport']}] {pick['expert']} -- {pick['pick']} "
                f"(Avg {score_display(pick['average_score'])} | OpenAI {score_display(pick['score_openai'])}, Gemini {score_display(pick['score_gemini'])})"
            )
    else:
        lines.append("No games with Avg >= 7.5 today.")

    return "\n".join(lines)


def build_summary_blocks(summary):
    overall = summary['overall']
    double_w, double_l, double_p, _ = get_stats_row(summary['double_good'], lambda x: True)
    strong_w, strong_l, strong_p, _ = get_stats_row(summary['strong_avg'], lambda x: True)
    blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"Betsy EOD Summary - {summary['date']}"[:150],
                "emoji": True,
            },
        },
        {
            "type": "context",
            "elements": [
                mrkdwn(
                    f"{overall['total']} picks from {summary['html_count']} HTML records and {summary['db_count']} DB rows"
                )
            ],
        },
        {
            "type": "section",
            "fields": [
                field_mrkdwn(f"*Overall*\n{format_summary_record(overall['wins'], overall['losses'], overall['pending'])}"),
                field_mrkdwn(f"*AI scored*\n{overall['ai_scored']}/{overall['total']}"),
                field_mrkdwn(f"*Double thumbs*\n{overall['double_good']} ({format_summary_record(double_w, double_l, double_p)})"),
                field_mrkdwn(f"*Avg >= 7.5*\n{overall['strong_avg']} ({format_summary_record(strong_w, strong_l, strong_p)})"),
            ],
        },
        {"type": "divider"},
    ]

    sport_fields = []
    for sport in sorted(summary['sports_map'].keys()):
        picks = summary['sports_map'][sport]
        w, l, p, _ = get_stats_row(picks, lambda x: True)
        ai_count = sum(
            1 for pick in picks
            if any(score_value(pick.get(name)) is not None for name in ('score_openai', 'score_gemini', 'average_score'))
        )
        label = SPORT_EMOJIS.get(sport, sport)
        sport_fields.append(field_mrkdwn(
            f"*{slack_escape(label)}*\n{format_summary_record(w, l, p)}\nAI scored {ai_count}/{len(picks)}"
        ))

    if sport_fields:
        blocks.append({"type": "section", "text": mrkdwn("*Sports*")})
        for index in range(0, min(len(sport_fields), 10), 10):
            blocks.append({"type": "section", "fields": sport_fields[index:index + 10]})
        blocks.append({"type": "divider"})

    expert_fields = []
    expert_rows = sorted(
        summary['experts_map'].items(),
        key=lambda item: (
            -sum(1 for pick in item[1] if pick['result'] is not None),
            -len(item[1]),
            item[0],
        ),
    )
    for expert, picks in expert_rows[:10]:
        w, l, p, _ = get_stats_row(picks, lambda x: True)
        expert_fields.append(field_mrkdwn(
            f"*{slack_escape(expert)}*\n{format_summary_record(w, l, p)}"
        ))

    if expert_fields:
        blocks.append({"type": "section", "text": mrkdwn("*Expert Results*")})
        blocks.append({"type": "section", "fields": expert_fields})
        if len(expert_rows) > len(expert_fields):
            blocks.append({
                "type": "context",
                "elements": [mrkdwn(f"Showing top {len(expert_fields)} of {len(expert_rows)} experts. Full fallback text has more detail.")],
            })
        blocks.append({"type": "divider"})

    double_good = summary['double_good']
    if double_good:
        lines = []
        for pick in double_good[:10]:
            lines.append(
                f"{result_icon(pick['result'])} *{slack_escape(pick['expert'])}* - {slack_escape(pick['pick'])}\n"
                f"{slack_escape(SPORT_EMOJIS.get(pick['sport'], pick['sport']))} | "
                f"OpenAI {score_display(pick['score_openai'])} | Gemini {score_display(pick['score_gemini'])} | Avg {score_display(pick['average_score'])}"
            )
        blocks.append({"type": "section", "text": mrkdwn(f"*Double Thumbsup Games* ({format_summary_record(double_w, double_l, double_p)})")})
        blocks.append({"type": "section", "text": mrkdwn("\n\n".join(lines))})
        if len(double_good) > 10:
            blocks.append({
                "type": "context",
                "elements": [mrkdwn(f"Showing first 10 of {len(double_good)} double thumbsup games.")],
            })
    else:
        blocks.append({
            "type": "section",
            "text": mrkdwn("*Double Thumbsup Games*\nNo double thumbsup games >= 5.5 today."),
        })

    strong_avg = summary['strong_avg']
    if strong_avg:
        lines = []
        for pick in strong_avg[:10]:
            lines.append(
                f"{result_icon(pick['result'])} *{slack_escape(pick['expert'])}* - {slack_escape(pick['pick'])}\n"
                f"{slack_escape(SPORT_EMOJIS.get(pick['sport'], pick['sport']))} | "
                f"Avg {score_display(pick['average_score'])} | OpenAI {score_display(pick['score_openai'])} | Gemini {score_display(pick['score_gemini'])}"
            )
        blocks.append({"type": "section", "text": mrkdwn(f"*Avg >= 7.5 Games* ({format_summary_record(strong_w, strong_l, strong_p)})")})
        blocks.append({"type": "section", "text": mrkdwn("\n\n".join(lines))})
        if len(strong_avg) > 10:
            blocks.append({
                "type": "context",
                "elements": [mrkdwn(f"Showing first 10 of {len(strong_avg)} games with Avg >= 7.5.")],
            })
    else:
        blocks.append({
            "type": "section",
            "text": mrkdwn("*Avg >= 7.5 Games*\nNo games with Avg >= 7.5 today."),
        })

    if overall['ai_scored'] == 0 and overall['total'] > 0:
        blocks.append({
            "type": "context",
            "elements": [mrkdwn("No OpenAI/Gemini scores were present in DB rows for this date; summary is based on visible HTML results.")],
        })

    return blocks[:50]


def post_to_slack(channel, text, blocks):
    client = WebClient(token=SLACK_TOKEN)
    post_kwargs = {
        "channel": resolve_channel(channel),
        "text": text,
        "blocks": blocks,
    }
    try:
        return client.chat_postMessage(**post_kwargs)
    except SlackApiError as e:
        if e.response.get("error") in BLOCK_FALLBACK_ERRORS:
            print(f"Block Kit post failed ({describe_slack_error(e)}); retrying as plain text.")
            post_kwargs.pop("blocks", None)
            return client.chat_postMessage(**post_kwargs)
        raise

def main():
    parser = argparse.ArgumentParser(description="Generate and post end of day picks summary to Slack")
    parser.add_argument('--date', type=str, default=None, help="Date in YYYY-MM-DD format (defaults to today)")
    parser.add_argument('--dry-run', action='store_true', help="Print the summary to stdout instead of posting to Slack")
    parser.add_argument('--channel', type=str, default=DEFAULT_CHANNEL, help=f"Slack channel name or ID (default: {DEFAULT_CHANNEL})")
    args = parser.parse_args()

    # Determine targeted date
    if args.date:
        target_date_str = args.date
    else:
        target_date_str = datetime.now().strftime("%Y-%m-%d")

    print(f"Generating End-Of-Day picks summary for: {target_date_str}")

    # 1. Extract pick details from gzip html file
    html_file = f"selenium/dk-{target_date_str}.picks.html.gz"
    html_picks = extract_picks_from_html(html_file)
    print(f"Extracted {len(html_picks)} picks from HTML file.")

    # 2. Connect to database and retrieve today's picks records
    try:
        conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
        cursor = conn.cursor()
    except Exception as e:
        print(f"Database connection error: {e}")
        sys.exit(1)

    try:
        db_picks = fetch_db_picks(cursor, target_date_str)
    except Exception as e:
        print(f"Database query error: {e}")
        conn.close()
        sys.exit(1)

    conn.close()
    print(f"Retrieved {len(db_picks)} picks from the database.")

    merged_picks = merge_picks(html_picks, db_picks)
    if not merged_picks:
        print("No picks recorded in HTML or database for this date. Exiting.")
        return

    summary = build_summary_model(merged_picks, target_date_str, len(html_picks), len(db_picks))
    slack_message = build_summary_text(summary)
    slack_blocks = build_summary_blocks(summary)

    # Post to Slack or print
    if args.dry_run:
        print("\n--- DRY RUN SUMMARY OUTPUT ---")
        print(slack_message)
        print("\n--- DRY RUN BLOCK KIT PAYLOAD ---")
        print(json.dumps(slack_blocks, indent=2))
        print("------------------------------")
    else:
        print("Posting summary to Slack...")
        try:
            post_to_slack(args.channel, slack_message, slack_blocks)
            print("Successfully posted to Slack!")
        except SlackApiError as e:
            print(f"Error posting to Slack: {describe_slack_error(e)}")
            sys.exit(1)

if __name__ == "__main__":
    main()
