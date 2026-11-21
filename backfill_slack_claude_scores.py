import os
import sys
import re
import time
import hashlib
import gzip
import json
import psycopg2
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

EMOJI_TO_SCORE = {
    '0-0': 0.0, '0-5': 0.5, '1-0': 1.0, '1-5': 1.5, '2-0': 2.0, '2-5': 2.5,
    '3-0': 3.0, '3-5': 3.5, '4-0': 4.0, '4-5': 4.5, '5-0': 5.0, '5-5': 5.5,
    '6-0': 6.0, '6-5': 6.5, '7-0': 7.0, '7-5': 7.5, '8-0': 8.0, '8-5': 8.5,
    '9-0': 9.0, '9-5': 9.5, '10-0': 10.0
}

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
    "betsy-live": "C0C2JCDNTLK",
    "player-props": "C0C5KRJ2SGK",
    "vsin-nhl-ai-sorted": "C0C5KRJ2SGK",
    "vsin-ai-sorted": "C0C5KRJ2SGK",
    "vsin_ai_sorted": "C0C5KRJ2SGK",
}

def get_slack_client(channel_id="C0AKB9QPHJ8"):
    token_candidates = []
    token_envs = [
        "SLACK_READ_TOKEN", "SLACK_API_TOKEN", "SLACK_BOT_TOKEN", "SLACK_API_KEY",
        "PICKALERTS_SLACK_TOKEN", "PICKALERTS_BOT_TOKEN",
        "CLAUDE_SLACK_TOKEN", "SLACK_CLAUDE_TOKEN", "SLACK_CLAUDE_API_TOKEN"
    ]
    for env in token_envs:
        tok = os.getenv(env)
        if tok and tok not in [t[1] for t in token_candidates]:
            token_candidates.append((f"env:{env}", tok))
    
    # betsy3 bot token known to have channels:history and reading permissions
    dev_token = "xoxb-624891322981-11679024596246-Ta1AFpCXuChdYb2Fr5NCyVFA"
    if dev_token not in [t[1] for t in token_candidates]:
        token_candidates.append(("dev_token", dev_token))

    for name, tok in token_candidates:
        client = WebClient(token=tok)
        try:
            client.conversations_history(channel=channel_id, limit=1)
            print(f"[backfill] Successfully authenticated with Slack token from {name}")
            return client
        except SlackApiError as e:
            err = e.response.get("error") if hasattr(e, "response") else str(e)
            if err == "ratelimited":
                print(f"[backfill] Slack token {name} is currently ratelimited; using without burning extra probes.")
                return client
            if err in ("missing_scope", "not_in_channel", "invalid_auth", "token_revoked", "account_inactive"):
                continue
            continue
        except Exception:
            continue

    print("[backfill] Fallback to default dev_token")
    return WebClient(token=dev_token)


def extract_score_from_text(text):
    if not text:
        return None
    m = re.search(r'(?:confidence_score|score|rating):\s*([0-9]+(?:\.[0-9]+)?)', text, re.IGNORECASE)
    if m:
        try:
            val = float(m.group(1))
            if 0 <= val <= 10:
                return val
        except ValueError:
            pass
    else:
        m2 = re.search(r'MAD_GOOD_BET[:\s\*]*([0-9]+(?:\.[0-9]+)?)', text, re.IGNORECASE)
        if m2:
            try:
                val = float(m2.group(1))
                if 0 <= val <= 10:
                    return val
            except ValueError:
                pass
        if "MAD_GOOD_BET" in text:
            return 8.0
    return None


def extract_expert_and_pick(text):
    """Extract expert_name and pick_text from Slack message text."""
    if not text:
        return "Unknown Expert", ""
    cleaned = re.sub(r'^:[a-zA-Z0-9_+\-]+:\s*', '', text.strip())
    if " -- " in cleaned:
        parts = cleaned.split(" -- ", 1)
        expert = parts[0].strip().strip('*_')
        pick = parts[1].strip()
        return expert, pick
    elif " - " in cleaned:
        parts = cleaned.split(" - ", 1)
        expert = parts[0].strip().strip('*_')
        pick = parts[1].strip()
        return expert, pick
    else:
        return "Unknown Expert", cleaned


def generate_mid(expert_name, pick_text, vsingameid=""):
    """Generate 7-digit numeric mid hash as done across betsy codebase."""
    composite = f"{vsingameid or ''}{expert_name or ''}{pick_text or ''}"
    digest = hashlib.md5(composite.encode("utf-8")).hexdigest()
    digits = "".join(c for c in digest if c.isdigit())[:7]
    if digits:
        return int(digits)
    return int(str(int(digest[:7], 16))[:7])


def backfill_claude_scores(channel_id="C0AKB9QPHJ8", dry_run=False, limit=100, oldest_first=False, use_cache=False, cache_file=None, debug=False):
    if not cache_file:
        cache_file = f"slack_cache_{channel_id}.json.gz"

    db_dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
    
    try:
        conn = psycopg2.connect(db_dsn)
        conn.autocommit = True
        c = conn.cursor()
    except Exception as exc:
        print(f"[backfill] Failed to connect to DB: {exc}")
        return

    cached_items = []
    loaded_from_cache = False

    if use_cache:
        if os.path.exists(cache_file):
            print(f"[backfill] Loading Slack history from cache file {cache_file}...")
            try:
                with gzip.open(cache_file, "rt", encoding="utf-8") as gf:
                    cached_items = json.load(gf)
                loaded_from_cache = True
                print(f"[backfill] Successfully loaded {len(cached_items)} cached message items.")
            except Exception as exc:
                print(f"[backfill] Failed to read cache file {cache_file}: {exc}. Fetching live from Slack API...")
        else:
            print(f"[backfill] --use-cache specified but {cache_file} does not exist. Fetching live from Slack API...")

    if not loaded_from_cache:
        prior_cache_map = {}
        prior_cache_list = []
        if os.path.exists(cache_file):
            try:
                with gzip.open(cache_file, "rt", encoding="utf-8") as gf:
                    prior_cache_list = json.load(gf) or []
                for it in prior_cache_list:
                    mts = (it.get("msg") or {}).get("ts")
                    if mts:
                        prior_cache_map[mts] = it
            except Exception:
                pass

        client = get_slack_client(channel_id=channel_id)
        print(f"[backfill] Fetching messages from channel {channel_id} (limit={limit if limit else 'all'})...")
        raw_messages = []
        cursor = None
        page_size = 200 if (not limit or limit > 200) else limit

        while True:
            try:
                kwargs = {"channel": channel_id, "limit": page_size}
                if cursor:
                    kwargs["cursor"] = cursor
                
                history = client.conversations_history(**kwargs)
                batch = history.get("messages", [])
                raw_messages.extend(batch)
                print(f"[backfill] Fetched {len(batch)} messages (Total accumulated: {len(raw_messages)})...")

                if limit and len(raw_messages) >= limit:
                    raw_messages = raw_messages[:limit]
                    break

                cursor = history.get("response_metadata", {}).get("next_cursor")
                if not cursor or not history.get("has_more", False):
                    break
            except SlackApiError as err:
                print(f"[backfill] Slack API error: {err}")
                break

        if not raw_messages and prior_cache_list:
            print(f"[backfill] Live fetch returned 0 messages; preserving and reusing {len(prior_cache_list)} cached items from {cache_file}.")
            cached_items = prior_cache_list
        else:
            print(f"[backfill] Scanned {len(raw_messages)} channel messages total. Fetching updated thread replies for cache...")
            cached_items = []
            live_reply_calls = 0
            rate_limited_replies = False
            for msg in raw_messages:
                ts_str = msg.get("ts")
                reply_count = int(msg.get("reply_count", 0) or 0)
                latest_reply = msg.get("latest_reply")
                prior_item = prior_cache_map.get(ts_str)
                prior_msg = (prior_item or {}).get("msg") or {}
                prior_replies = (prior_item or {}).get("replies") or []

                replies = []
                if ts_str and reply_count > 0:
                    # Reuse cached thread replies when reply_count and latest_reply haven't changed
                    if (
                        prior_replies
                        and int(prior_msg.get("reply_count", 0) or 0) == reply_count
                        and prior_msg.get("latest_reply") == latest_reply
                    ):
                        replies = prior_replies
                    elif not rate_limited_replies and live_reply_calls < 12:
                        try:
                            if live_reply_calls > 0:
                                time.sleep(1.2)
                            replies = client.conversations_replies(channel=channel_id, ts=ts_str).get("messages", [])
                            live_reply_calls += 1
                        except SlackApiError as rep_err:
                            err_code = rep_err.response.get("error") if hasattr(rep_err, "response") else ""
                            if err_code == "ratelimited":
                                rate_limited_replies = True
                            replies = prior_replies
                    else:
                        replies = prior_replies
                cached_items.append({"msg": msg, "replies": replies})

            if cached_items:
                try:
                    with gzip.open(cache_file, "wt", encoding="utf-8") as gf:
                        json.dump(cached_items, gf, indent=2)
                    print(f"[backfill] Saved {len(cached_items)} message items ({live_reply_calls} live thread fetches) to {cache_file}")
                except Exception as exc:
                    print(f"[backfill] Failed to write cache file {cache_file}: {exc}")

    if limit and len(cached_items) > limit:
        cached_items = cached_items[:limit]

    print(f"[backfill] Processing {len(cached_items)} message items...")
    if oldest_first:
        print("[backfill] Reversing message processing order (oldest first)...")
        cached_items.reverse()

    updated_count = 0

    for item in cached_items:
        msg = item.get("msg", {})
        replies = item.get("replies", [])
        ts_str = msg.get("ts")
        if not ts_str:
            continue
        
        parent_text = (msg.get("text") or "").strip()
        if debug and replies:
            print("\n" + "=" * 70)
            print(f"[debug] Message ts={ts_str}")
            print(f"[debug] Text: {parent_text[:120]!r}")
            print(f"[debug] Total thread replies: {len(replies)}")

        scores = {"claude": None, "openai": None, "gemini": None}
        texts = {"claude": [], "openai": [], "gemini": []}

        if replies:
            for idx, reply in enumerate(replies, 1):
                text = (reply.get("text") or "").strip()
                if not text:
                    continue

                is_parent = (reply.get("ts") == ts_str and len(replies) > 1)
                if is_parent:
                    if debug:
                        print(f"  [reply #{idx}] Skipped (is parent prompt message in thread)")
                    continue

                bot_name = (reply.get("bot_profile", {}).get("name") or "").lower()
                text_lower = text.lower()

                is_gemini=False
                is_openai=False
                is_claude=False

                is_gemini = any(k in bot_name for k in ["gemini"]) or any(k in text_lower for k in ["gemini", "gemma", "gemme"])
                if not is_gemini:
                    is_openai = any(k in bot_name for k in ["openai", "gpt", "chatgpt"]) or any(k in text_lower for k in ["openai","gpt-4", "gpt-5.5", "gpt-4o", "chatgpt"])
                if not is_openai:
                    is_claude = any(k in bot_name for k in ["claude", "fable", "anthropic","joe"]) or "claude" in text_lower

                fallback_claude = False
                if not (is_gemini or is_openai or is_claude):
                    if any(k in text_lower for k in ["confidence", "rating:", "prediction:", "score:"]):
                        is_claude = True
                        fallback_claude = True

                provider_keys = []
                if is_claude:
                    provider_keys.append("claude")
                if is_openai:
                    provider_keys.append("openai")
                if is_gemini:
                    provider_keys.append("gemini")

                extracted_score = extract_score_from_text(text)
                if debug:
                    snippet = text.replace('\n', ' ')[:100]
                    print(f"  [reply #{idx}] bot={bot_name!r} | text={snippet!r}")
                    print(f"            -> Categorized as: {provider_keys} {'(via keyword fallback)' if fallback_claude else ''}")
                    print(f"            -> Extracted Score: {extracted_score}")

                for pkey in provider_keys:
                    if text not in texts[pkey]:
                        texts[pkey].append(text)
                    if extracted_score is not None and scores[pkey] is None:
                        scores[pkey] = extracted_score

        # Handle emoji reactions on parent message if no thread score found for Claude
        reactions = msg.get("reactions", [])
        react_names = [f":{r.get('name')}:" for r in reactions if r.get("name")]
        react_score = None
        for r in reactions:
            r_name = r.get("name", "")
            if r_name in EMOJI_TO_SCORE:
                react_score = EMOJI_TO_SCORE[r_name]
                break

        if react_score is not None and scores["claude"] is None:
            gemini_rounded = round(scores["gemini"] * 2) / 2 if scores["gemini"] is not None else None
            if gemini_rounded is None or react_score != gemini_rounded:
                scores["claude"] = react_score
                if not texts["claude"]:
                    texts["claude"].append(f"Slack Reaction: {' '.join(react_names)} (Score: {react_score}/10)")
                if debug and replies:
                    print(f"  [reaction] Settled Claude score from reaction: {react_score} ({' '.join(react_names)})")

        if debug and replies:
            print(f"[debug] Aggregated Scores: Claude={scores['claude']}, OpenAI={scores['openai']}, Gemini={scores['gemini']}")
            print(f"[debug] Text counts: Claude={len(texts['claude'])}, OpenAI={len(texts['openai'])}, Gemini={len(texts['gemini'])}")

        prediction_texts = {
            pkey: "\n\n---\n\n".join(texts[pkey]) if texts[pkey] else None
            for pkey in ("claude", "openai", "gemini")
        }

        has_any_data = any([
            scores["claude"] is not None or prediction_texts["claude"] is not None,
            scores["openai"] is not None or prediction_texts["openai"] is not None,
            scores["gemini"] is not None or prediction_texts["gemini"] is not None
        ])

        if has_any_data:
            try:
                slack_ts_float = float(ts_str)
            except ValueError:
                continue

            c.execute("""
                SELECT mid FROM temp.picks
                WHERE ABS(slack_message_id - %s) < 0.001
            """, (slack_ts_float,))
            db_row = c.fetchone()

            expert_name, pick_text = extract_expert_and_pick(msg.get("text", ""))
            generated_mid = generate_mid(expert_name, pick_text)
            
            if db_row:
                mid = db_row[0]
                print(f"[backfill] Matched ts={ts_str} to mid={mid} -> Claude={scores['claude']}, OpenAI={scores['openai']}, Gemini={scores['gemini']}")
                if not dry_run:
                    c.execute("""
                        UPDATE temp.picks
                        SET score_claude = COALESCE(%s, score_claude),
                            prediction_claude_text = COALESCE(%s, prediction_claude_text),
                            score_openai = COALESCE(%s, score_openai),
                            prediction_openai_text = COALESCE(%s, prediction_openai_text),
                            score_gemini = COALESCE(%s, score_gemini),
                            prediction_gemini_text = COALESCE(%s, prediction_gemini_text),
                            expert_name = COALESCE(expert_name, %s),
                            pick_text = COALESCE(pick_text, %s)
                        WHERE mid = %s
                    """, (
                        scores["claude"], prediction_texts["claude"],
                        scores["openai"], prediction_texts["openai"],
                        scores["gemini"], prediction_texts["gemini"],
                        expert_name, pick_text, mid
                    ))
                    updated_count += 1
            else:
                # Secondary lookup by expert_name and clean pick text
                clean_pick = re.sub(r'\[(.*?)\]\(/propicks/game/\?[^)]+\)', r'\1', pick_text or "")
                clean_pick = re.sub(r'\(/propicks/game/\?[^)]+\)', '', clean_pick).strip()
                c.execute("""
                    SELECT mid, vsingameid FROM temp.picks
                    WHERE LOWER(TRIM(expert_name)) = LOWER(TRIM(%s))
                      AND (
                          LOWER(TRIM(pick_text)) = LOWER(TRIM(%s))
                          OR LOWER(REGEXP_REPLACE(pick_text, '\\[(.*?)\\]\\(/propicks/game/\\?[^)]+\\)', '\\1', 'g')) = LOWER(%s)
                      )
                    ORDER BY (vsingameid IS NOT NULL AND vsingameid <> '') DESC, (slack_message_id IS NOT NULL) DESC, created_at DESC
                    LIMIT 1
                """, (expert_name, pick_text, clean_pick.lower()))
                matched_pick = c.fetchone()

                target_mid = matched_pick[0] if matched_pick else generated_mid
                if matched_pick:
                    print(f"[backfill] Matched by text to existing DB mid={target_mid} (vsingameid={matched_pick[1]}) -> Claude={scores['claude']}")
                else:
                    print(f"[backfill] Found AI reply on ts={ts_str} but no matching row in DB. Upserting with generated mid={generated_mid}...")

                if not dry_run:
                    c.execute("""
                        SELECT mid FROM temp.picks WHERE mid = %s
                    """, (target_mid,))
                    existing = c.fetchone()
                    if existing:
                        c.execute("""
                            UPDATE temp.picks
                            SET slack_message_id = COALESCE(slack_message_id, %s),
                                score_claude = COALESCE(%s, score_claude),
                                prediction_claude_text = COALESCE(%s, prediction_claude_text),
                                score_openai = COALESCE(%s, score_openai),
                                prediction_openai_text = COALESCE(%s, prediction_openai_text),
                                score_gemini = COALESCE(%s, score_gemini),
                                prediction_gemini_text = COALESCE(%s, prediction_gemini_text),
                                expert_name = COALESCE(expert_name, %s),
                                pick_text = COALESCE(pick_text, %s)
                            WHERE mid = %s
                        """, (
                            slack_ts_float,
                            scores["claude"], prediction_texts["claude"],
                            scores["openai"], prediction_texts["openai"],
                            scores["gemini"], prediction_texts["gemini"],
                            expert_name, pick_text, target_mid
                        ))
                    else:
                        c.execute("""
                            INSERT INTO temp.picks (
                                mid, expert_name, pick_text, slack_message_id,
                                score_claude, prediction_claude_text,
                                score_openai, prediction_openai_text,
                                score_gemini, prediction_gemini_text,
                                created_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                        """, (
                            target_mid, expert_name, pick_text, slack_ts_float,
                            scores["claude"], prediction_texts["claude"],
                            scores["openai"], prediction_texts["openai"],
                            scores["gemini"], prediction_texts["gemini"]
                        ))
                    updated_count += 1

    print(f"[backfill] Complete! Updated {updated_count} rows in temp.picks.")
    conn.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Fast backfill AI scores from Slack into DB")
    parser.add_argument("--dry-run", action="store_true", help="Print updates without modifying DB")
    parser.add_argument("--channel", default="C0AKB9QPHJ8", help="Slack channel ID")
    parser.add_argument("--limit", type=int, default=100, help="Max number of channel messages to scan (0 for all)")
    parser.add_argument("--all", action="store_true", help="Scan entire channel history without limit")
    parser.add_argument("--oldest-first", action="store_true", help="Process messages from oldest to newest")
    parser.add_argument("--use-cache", action="store_true", help="Use cached gzip file if available instead of fetching live from Slack")
    parser.add_argument("--cache-file", default=None, help="Custom gzip cache filepath (defaults to slack_cache_<channel_id>.json.gz)")
    parser.add_argument("--debug", action="store_true", help="Print debug information on message categorization & scores")
    args = parser.parse_args()
    
    limit = 0 if args.all else args.limit
    backfill_claude_scores(
        channel_id=args.channel,
        dry_run=args.dry_run,
        limit=limit,
        oldest_first=args.oldest_first,
        use_cache=args.use_cache,
        cache_file=args.cache_file,
        debug=args.debug
    )
