import hashlib
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

from django.conf import settings
from django.urls import reverse

LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
GAME_ID_RE = re.compile(r"gameid=([A-Za-z0-9]+)")
EVENT_DATE_RE = re.compile(r"eventdate=(\d{4}-\d{2}-\d{2})")
EVENT_TIME_RE = re.compile(r"\b(\d{1,2}:\d{2}\s+[AP]M\s+ET)\b", re.IGNORECASE)
POSTED_AT_RE = re.compile(r"(\d{4}-\d{2}-\d{2}\s+@\s+.+)$")
POSTED_SHORT_RE = re.compile(
    r"([A-Z][a-z]{2}\s+\d{1,2},\s+\d{1,2}:\d{2}\s+[AP]M|\d{4}-\d{2}-\d{2}\s+@\s+\d{1,2}:\d{2}\s+[AP]M)"
)
PP_TAG_SUFFIX_RE = re.compile(
    r"(?:\s*(?:"
    r"PP|SS|Parlay|Teaser|Draw|Other|Team total|"
    r"(?:1st|2nd|3rd|4th|First|Second)\s+(?:half|quarter|period|set|inning|5 innings)\s+(?:total|spread|money\s*line|run\s*line|puck\s*line)|"
    r"(?:1st|2nd|3rd|4th|First|Second)\s+(?:half|quarter|period|set|inning|5 innings)"
    r"))\s*$",
    re.IGNORECASE,
)


def extract_markdown_links(value):
    """
    Returns a list of (start_idx, end_idx, anchor_text, url) for all markdown links
    [anchor](url) in value, properly handling nested square brackets inside anchor_text
    such as `[Pick text [1.5 units]](/propicks/game/?gameid=...)`.
    """
    if not value:
        return []
    text = str(value)
    links = []
    i = 0
    pattern = re.compile(r"\]\(([^)]+)\)")
    while i < len(text):
        m = pattern.search(text, i)
        if not m:
            break
        close_bracket_idx = m.start()
        url_end_idx = m.end()
        url = m.group(1)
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
            anchor = text[open_idx + 1 : close_bracket_idx]
            links.append((open_idx, url_end_idx, anchor, url))
            i = url_end_idx
        else:
            i = close_bracket_idx + 1
    return links


def normalize_spaces(value):
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def strip_markdown_links(value):
    """
    Strips Markdown links [text](url) from value, correctly handling nested brackets
    inside the anchor text (e.g. `[Pick text [1.5 units]](/propicks/...)` -> `Pick text [1.5 units]`).
    Also strips HTML tags, raw markdown URLs, and normalizes whitespace.
    """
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
        # Find matching opening bracket [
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
    return normalize_spaces(res)


def markdown_cells(line):
    line = line.strip()
    if not line.startswith("|"):
        return []
    return [cell.strip() for cell in line.strip("|").split("|")]


def first_link_text(value):
    match = LINK_RE.search(value or "")
    if match:
        return normalize_spaces(match.group(1))
    return strip_markdown_links(value)


def pick_mid(vsingameid, expert_name, pick_text):
    composite = f"{vsingameid or ''}{expert_name or ''}{pick_text or ''}"
    digest = hashlib.md5(composite.encode("utf-8")).hexdigest()
    digits = "".join(char for char in digest if char.isdigit())
    return int(digits[:7]) if digits else None


def parse_vsin_pair(meta_cells, pick_cells):
    sport = first_link_text(meta_cells[0]).upper() if meta_cells else ""
    expert_meta = strip_markdown_links(meta_cells[1] if len(meta_cells) > 1 else "")
    expert_parts = [part.strip() for part in expert_meta.split(" - ") if part.strip()]
    expert_name = expert_parts[0] if expert_parts else expert_meta
    posted_at = ""
    posted_match = POSTED_AT_RE.search(expert_meta)
    if posted_match:
        posted_at = posted_match.group(1)
    show_name = ""
    if len(expert_parts) > 2:
        show_name = " - ".join(expert_parts[1:-1])
    elif len(expert_parts) == 2 and not posted_at:
        show_name = expert_parts[1]

    prop_label = strip_markdown_links(meta_cells[2] if len(meta_cells) > 2 else "")
    book = strip_markdown_links(meta_cells[3] if len(meta_cells) > 3 else "")
    result_cell = strip_markdown_links(pick_cells[0] if pick_cells else "")
    result_label = ""
    result_score = ""
    if "---" in result_cell:
        parts = result_cell.split("---", 1)
        raw_sc = parts[0].strip()
        result_label = parts[1].strip().upper()
        if raw_sc:
            result_score = re.sub(r'\s*-\s*', '-', raw_sc)
    else:
        result_label = result_cell.strip().upper()
    event_cell_raw = pick_cells[1] if len(pick_cells) > 1 else ""
    event_cell = strip_markdown_links(event_cell_raw)
    vsingameid_match = GAME_ID_RE.search(event_cell_raw)
    event_date_match = EVENT_DATE_RE.search(event_cell_raw)
    event_time_match = EVENT_TIME_RE.search(event_cell)
    pick_text = event_cell.split("---", 1)[-1].strip() if "---" in event_cell else event_cell
    pick_text = strip_markdown_links(pick_text)
    vsingameid = vsingameid_match.group(1) if vsingameid_match else ""

    return {
        "mid": pick_mid(vsingameid, expert_name, pick_text),
        "sport": sport,
        "expert_name": expert_name,
        "show_name": show_name,
        "posted_at": posted_at,
        "book": book,
        "is_prop": bool(prop_label),
        "result_label": result_label,
        "result_class": result_class(result_label),
        "result_score": result_score,
        "event_date": event_date_match.group(1) if event_date_match else "",
        "event_time": event_time_match.group(1).upper() if event_time_match else "",
        "vsingameid": vsingameid,
        "pick_text": pick_text,
        "db_backed": False,
        "source": "Markdown",
    }


def parse_vsin_single_row(cells):
    """
    Parses a single-row VSiN ProPicks markdown entry (VSiN's updated tr.pp-row layout):
    | [score] [WIN/LOSS/–] | [SPORT](/propicks/sport/?...) [#1][Expert](/propicks/vsinexpert/?...) Show Date [BOOK] [YYYY-MM-DD](/propicks/eventdate/?...) HH:MM PM ET [Status] [Matchup](/propicks/game/?...) [Pick](/propicks/game/?...) [Tag] |
    """
    side_col = strip_markdown_links(cells[0] if cells else "")
    main_col = cells[1] if len(cells) > 1 else ""

    result_label = ""
    result_score = ""
    side_clean = normalize_spaces(side_col)
    m_res = re.search(r"\b(WIN|LOSS|PUSH|CAN|CANCELLED)\b\s*$", side_clean, re.IGNORECASE)
    if m_res:
        result_label = m_res.group(1).upper()
        raw_sc = side_clean[: m_res.start()].strip()
        if raw_sc and raw_sc not in ("–", "-", "—"):
            result_score = re.sub(r"\s*-\s*", "-", raw_sc)

    links = extract_markdown_links(main_col)
    sport = ""
    expert_name = ""
    event_date = ""
    sport_end = 0
    expert_end = 0
    eventdate_start = len(main_col)
    eventdate_end = 0
    game_links = []

    for start, end, anchor, url in links:
        if ("/propicks/sport/" in url or "sportid=" in url) and not sport:
            sport = normalize_spaces(anchor).upper()
            sport_end = end
        elif "vsinexpertid=" in url and not expert_name:
            expert_name = normalize_spaces(anchor)
            expert_end = end
        elif "eventdate=" in url and not event_date:
            m_ed = EVENT_DATE_RE.search(url)
            event_date = m_ed.group(1) if m_ed else normalize_spaces(anchor)
            eventdate_start = start
            eventdate_end = end
        elif "gameid=" in url:
            game_links.append((start, end, anchor, url))

    if not event_date:
        m_ed = EVENT_DATE_RE.search(main_col)
        if m_ed:
            event_date = m_ed.group(1)

    between_expert_and_date = strip_markdown_links(main_col[expert_end:eventdate_start])
    show_name = ""
    posted_at = ""
    book = ""
    m_post = POSTED_SHORT_RE.search(between_expert_and_date)
    if m_post:
        posted_at = m_post.group(1).strip()
        show_name = between_expert_and_date[: m_post.start()].strip(" -–")
        after_post = between_expert_and_date[m_post.end() :].strip()
        if after_post in {"DK", "FD", "MGM", "BETMGM", "CIRCA", "CZR", "CAESARS", "ESPN", "B365", "FAN", "FANDUEL", "DRAFTKINGS", "BR", "PN", "HR", "BOL"}:
            book = after_post
    else:
        show_name = between_expert_and_date.strip(" -–")

    after_date_raw = main_col[eventdate_end:] if eventdate_end else main_col
    after_date_clean = strip_markdown_links(after_date_raw)
    m_time = EVENT_TIME_RE.search(after_date_clean)
    event_time = m_time.group(1).upper() if m_time else ""

    vsingameid = ""
    raw_pick = ""
    if len(game_links) >= 2:
        # First game link is the matchup in .pp-when; last game link is the pick in .pp-play
        pick_link = game_links[-1]
        m_gid = GAME_ID_RE.search(pick_link[3]) or GAME_ID_RE.search(game_links[0][3])
        vsingameid = m_gid.group(1) if m_gid else ""
        raw_pick = pick_link[2] + main_col[pick_link[1] :]
    elif len(game_links) == 1:
        only_link = game_links[0]
        m_gid = GAME_ID_RE.search(only_link[3])
        vsingameid = m_gid.group(1) if m_gid else ""
        after_link = main_col[only_link[1] :].strip()
        after_link_stripped = PP_TAG_SUFFIX_RE.sub("", after_link).strip()
        if after_link_stripped:
            raw_pick = after_link
        else:
            raw_pick = only_link[2] + main_col[only_link[1] :]
    else:
        tail = after_date_clean
        if m_time:
            tail = tail[m_time.end() :].strip()
        tail = re.sub(r"^(?:Final|Live|In Progress|Postponed|Delayed)\b\s*", "", tail, flags=re.IGNORECASE)
        raw_pick = tail

    m_tag = PP_TAG_SUFFIX_RE.search(raw_pick)
    tag_text = ""
    if m_tag:
        tag_text = m_tag.group(0).strip().upper()
        raw_pick = raw_pick[: m_tag.start()].strip()

    pick_text = strip_markdown_links(raw_pick)
    is_prop_tag = tag_text == "PP"
    is_prop = is_prop_pick(pick_text, is_prop_flag=is_prop_tag)

    return {
        "mid": pick_mid(vsingameid, expert_name, pick_text),
        "sport": sport,
        "expert_name": expert_name,
        "show_name": show_name,
        "posted_at": posted_at,
        "book": book,
        "is_prop": is_prop,
        "result_label": result_label,
        "result_class": result_class(result_label),
        "result_score": result_score,
        "event_date": event_date,
        "event_time": event_time,
        "vsingameid": vsingameid,
        "pick_text": pick_text,
        "db_backed": False,
        "source": "Markdown",
    }


def parse_vsin_pcard_line(line):
    """
    Parses VSiN's updated `div.pp-pcard` markdown line:
    `[NHL](/propicks/sport/?sportid=nhl&timeframe=current)Today 8:07 PM ET0-0–1.5u0m ago![](/img/vsinexperts/headshot_1260.png)[**Jensen Lewis**](/propicks/vsinexpert/?vsinexpertid=1260&timeframe=current)VSiN By the Books[Lightning at Wild - OVER (6.5) (-113)](/propicks/game/?gameid=20261107NHL00116)`
    """
    links = extract_markdown_links(line)
    sport = ""
    expert_name = ""
    sport_end = 0
    expert_start = 0
    expert_end = 0
    game_links = []

    for start, end, anchor, url in links:
        if ("/propicks/sport/" in url or "sportid=" in url) and not sport:
            sport = normalize_spaces(anchor.replace("*", "")).upper()
            sport_end = end
        elif "vsinexpertid=" in url and not expert_name:
            expert_name = normalize_spaces(anchor.replace("*", ""))
            expert_start = start
            expert_end = end
        elif "gameid=" in url:
            game_links.append((start, end, anchor, url))

    if not expert_name or not game_links:
        return {}

    pick_link = game_links[-1]
    m_gid = GAME_ID_RE.search(pick_link[3])
    vsingameid = m_gid.group(1) if m_gid else ""
    pick_text = normalize_spaces(strip_markdown_links(pick_link[2]))

    event_date = ""
    if len(vsingameid) >= 8 and vsingameid[:8].isdigit():
        event_date = f"{vsingameid[:4]}-{vsingameid[4:6]}-{vsingameid[6:8]}"

    header_segment = strip_markdown_links(line[sport_end:expert_start])
    m_time = re.search(r"(\d{1,2}:\d{2}\s*[AP]M\s*ET)", header_segment, re.IGNORECASE)
    event_time = normalize_spaces(m_time.group(1)).upper() if m_time else ""

    result_label = ""
    m_res = re.search(r"\b(WIN|LOSS|PUSH|CAN|CANCELLED)\b", header_segment, re.IGNORECASE)
    if m_res:
        result_label = m_res.group(1).upper()

    result_score = ""
    m_sc = re.search(r"\b(\d+\s*-\s*\d+)\b", header_segment)
    if m_sc:
        result_score = re.sub(r"\s*-\s*", "-", m_sc.group(1))

    m_post = POSTED_SHORT_RE.search(header_segment)
    posted_at = m_post.group(1).strip() if m_post else ""

    book = ""
    for b_tok in ("CIRCA", "DRAFTKINGS", "FANDUEL", "BETMGM", "CAESARS", "DK", "FD", "MGM", "CZR", "ESPN"):
        if re.search(rf"(?:–|-|\b){b_tok}(?:\d|\b)", header_segment):
            book = b_tok
            break

    show_name = normalize_spaces(strip_markdown_links(line[expert_end : pick_link[0]])).strip(" -–")
    is_prop = is_prop_pick(pick_text, is_prop_flag=False)

    return {
        "mid": pick_mid(vsingameid, expert_name, pick_text),
        "sport": sport,
        "expert_name": expert_name,
        "show_name": show_name,
        "posted_at": posted_at,
        "book": book,
        "is_prop": is_prop,
        "result_label": result_label,
        "result_class": result_class(result_label),
        "result_score": result_score,
        "event_date": event_date,
        "event_time": event_time,
        "vsingameid": vsingameid,
        "pick_text": pick_text,
        "db_backed": False,
        "source": "Markdown",
    }


def parse_vsin_picks_markdown(content, limit=500):
    rows = []
    lines = [line for line in content.splitlines() if line.strip().startswith("|")]
    if not lines:
        # Handle VSiN's div.pp-pcard markdown lines (no pipe delimiters)
        for raw_line in content.splitlines():
            s_line = raw_line.strip()
            if "vsinexpertid=" in s_line and "gameid=" in s_line:
                parsed = parse_vsin_pcard_line(s_line)
                if parsed.get("expert_name") and parsed.get("pick_text"):
                    rows.append(parsed)
                    if len(rows) >= limit:
                        break
        return rows
    index = 0
    while index < len(lines):
        cells = markdown_cells(lines[index])
        is_single_row = (
            len(cells) >= 2
            and "vsinexpertid=" in (cells[1] or "")
            and any(tok in (cells[1] or "") for tok in ("/propicks/sport/", "eventdate=", "gameid="))
        )
        if is_single_row:
            parsed = parse_vsin_single_row(cells)
            if parsed.get("expert_name") and parsed.get("pick_text"):
                rows.append(parsed)
                if len(rows) >= limit:
                    break
            index += 1
            continue

        if index + 1 < len(lines):
            meta_cells = cells
            pick_cells = markdown_cells(lines[index + 1])
            is_meta = len(meta_cells) >= 2 and "vsinexpertid=" in (meta_cells[1] or "")
            is_pick = (
                len(pick_cells) >= 2
                and "vsinexpertid=" not in (pick_cells[1] or "")
                and ("gameid=" in pick_cells[1] or "---" in pick_cells[1])
            )
            if is_meta and is_pick:
                rows.append(parse_vsin_pair(meta_cells, pick_cells))
                index += 2
                if len(rows) >= limit:
                    break
                continue
        index += 1
    return rows


def candidate_vsin_pick_paths():
    candidates = []
    env_path = os.environ.get("VSIN_PICKS_FILE")
    if env_path:
        candidates.append(Path(env_path).expanduser())

    repo_dir = Path(settings.BASE_DIR).resolve().parent
    candidates.extend(
        [
            repo_dir / "todays_splits" / "vsin.picks.md",
            repo_dir.parent / "betsy" / "todays_splits" / "vsin.picks.md",
        ]
    )

    seen = set()
    for path in candidates:
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        yield resolved


def load_vsin_markdown_stream(limit=500):
    repo_dir = Path(settings.BASE_DIR).resolve().parent
    todays_splits = repo_dir / "todays_splits"

    # Self-healing decompress & convert if md is empty or missing
    gz_path = todays_splits / "vsin.picks.html.gz"
    html_path = todays_splits / "vsin.picks.html"
    md_path = todays_splits / "vsin.picks.md"

    if gz_path.exists():
        if not html_path.exists() or html_path.stat().st_size == 0:
            try:
                import gzip
                with gzip.open(gz_path, "rb") as f_in, open(html_path, "wb") as f_out:
                    f_out.write(f_in.read())
                print(f"[vsin] Decompressed {gz_path} -> {html_path}")
            except Exception as exc:
                print(f"[vsin] Error decompressing gz: {exc}")

    should_convert = False
    if not md_path.exists() or md_path.stat().st_size == 0:
        should_convert = True
    else:
        try:
            sample_rows = parse_vsin_picks_markdown(md_path.read_text(encoding="utf-8", errors="replace"), limit=5)
            if not sample_rows:
                should_convert = True
        except Exception:
            should_convert = True

    if html_path.exists() and html_path.stat().st_size > 0 and should_convert:
        try:
            import subprocess
            import sys
            subprocess.run([sys.executable, str(repo_dir / "mdconvert.py")], cwd=repo_dir, check=False)
            print(f"[vsin] Converted {html_path} -> {md_path}")
        except Exception as exc:
            print(f"[vsin] Error converting html to md: {exc}")

    paths = list(candidate_vsin_pick_paths())
    for path in paths:
        if path.exists():
            try:
                rows = parse_vsin_picks_markdown(path.read_text(encoding="utf-8"), limit)
                if rows:
                    return rows, str(path), ""
            except OSError as exc:
                return [], str(path), f"Unable to read VSiN pick stream: {exc}"
    return [], "", "No valid vsin.picks.md file found in todays_splits."


def result_class(label):
    label = (label or "").upper()
    if label == "WIN":
        return "pill-win"
    if label == "LOSS":
        return "pill-loss"
    if label in {"PUSH", "CAN", "CANCELLED"}:
        return "pill-neutral"
    return ""


def score_label(value):
    if value is None:
        return "-"
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "-"
    if value == -99:
        return "Pass"
    if value < 0:
        return "Pending"
    return f"{value:g}"


def score_class(value):
    if value is None:
        return "score-empty"
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "score-empty"
    if value == -99:
        return "score-pass"
    if value < 0:
        return "score-pending"
    if value >= 7.5:
        return "score-strong"
    if value <= 2.5:
        return "score-fade"
    return "score-neutral"


def provider_rows(db_pick):
    providers = []
    for key, label, score_attr, text_attr in (
        ("openai", "OpenAI", "score_openai", "prediction_openai_text"),
        ("gemini", "Gemini", "score_gemini", "prediction_gemini_text"),
        ("gpt_oss", "GPT-OSS 120B", "score_gpt_oss", "prediction_gpt_oss_text"),
        ("claude", "Claude Opus 5.5", "score_claude", "prediction_claude_text"),
        ("grok", "Grok 4.6", "score_grok", "prediction_grok_text"),
    ):
        score = getattr(db_pick, score_attr, None) if db_pick else None
        text = getattr(db_pick, text_attr, "") if db_pick else ""
        providers.append(
            {
                "key": key,
                "label": label,
                "score": score,
                "score_label": score_label(score),
                "score_class": score_class(score),
                "text": text or "",
            }
        )
    return providers


def result_from_db(value):
    if value is True:
        return "WIN"
    if value is False:
        return "LOSS"
    return ""


def parse_match_datetime(event_date, event_time):
    from datetime import datetime
    if not event_date:
        return None
    try:
        if event_time:
            time_clean = re.sub(r"\s+ET$", "", str(event_time).strip(), flags=re.IGNORECASE)
            full_str = f"{event_date} {time_clean}"
            return datetime.strptime(full_str, "%Y-%m-%d %I:%M %p")
        return datetime.strptime(event_date, "%Y-%m-%d")
    except Exception:
        return None


LAST_REFRESHED_FILE = Path(settings.BASE_DIR).resolve().parent / "todays_splits" / "vsin_last_refreshed.json"


def get_last_refreshed_info():
    from datetime import datetime
    if LAST_REFRESHED_FILE.exists():
        try:
            import json
            data = json.loads(LAST_REFRESHED_FILE.read_text(encoding="utf-8"))
            iso_str = data.get("last_refreshed_at")
            if iso_str:
                dt = datetime.fromisoformat(iso_str)
                now = datetime.now()
                # strip tzinfo for simple comparison if needed
                dt_naive = dt.replace(tzinfo=None)
                diff = int((now - dt_naive).total_seconds() // 60)
                if diff < 1:
                    label = "Just now"
                elif diff == 1:
                    label = "1 minute ago"
                elif diff < 60:
                    label = f"{diff} minutes ago"
                else:
                    hours = diff // 60
                    label = f"{hours} hour{'s' if hours > 1 else ''} ago"
                return {"iso": iso_str, "label": label, "dt": dt}
        except Exception as exc:
            print(f"[vsin] Error reading last refreshed info: {exc}")
    return {"iso": None, "label": "Never", "dt": None}


def update_last_refreshed_info():
    from datetime import datetime
    try:
        import json
        os.makedirs(LAST_REFRESHED_FILE.parent, exist_ok=True)
        data = {"last_refreshed_at": datetime.now().isoformat()}
        LAST_REFRESHED_FILE.write_text(json.dumps(data), encoding="utf-8")
    except Exception as exc:
        print(f"[vsin] Error updating last refreshed info: {exc}")


_SCHEDULER_STARTED = False
_SCHEDULER_LOCK = Lock() if "Lock" in globals() else None
_SCHEDULER_LOCK_FD = None


def is_vsin_paused():
    val = os.getenv("VSIN_PAUSED") or os.getenv("VSIN_PICKS_PAUSED")
    if val in ("1", "true", "yes"):
        return True
    try:
        from chrome_hourly_lifecycle import is_vsin_paused_by_hourly_schedule
        if is_vsin_paused_by_hourly_schedule():
            return True
    except Exception:
        pass
    try:
        from vsin_captcha_guard import is_vsin_captcha_tripped
        if is_vsin_captcha_tripped(probe_chrome=True, caller="django/sports/vsin.py"):
            return True
    except Exception:
        pass
    return False


def is_vsin_picks_active_hours(now_dt=None):
    """
    Returns True if within active hours for polling VSiN picks: 7:00 AM to 2:00 AM EST.
    Returns False during the overnight break: 2:00 AM to 7:00 AM EST.
    """
    from zoneinfo import ZoneInfo
    from datetime import datetime, time
    now_est = now_dt or datetime.now(ZoneInfo("America/New_York"))
    # Overnight break between 2:00 AM and 7:00 AM EST
    if time(2, 0) <= now_est.time() < time(7, 0):
        return False
    return True


def start_background_vsin_scheduler():
    import sys
    # Never start the background scheduler inside standalone CLI scripts (e.g., check_starting_soon_alerts.py,
    # run_all.py, betsy_watchdog.py) that call django.setup() and may inherit VSIN_CRON_ENABLED=1.
    argv0_base = os.path.basename(sys.argv[0] if sys.argv else "").lower()
    is_runserver = argv0_base == "manage.py" and "runserver" in sys.argv
    is_gunicorn = (
        "gunicorn" in argv0_base
        or any("gunicorn" in os.path.basename(arg).lower() for arg in sys.argv)
    )
    if not (is_runserver or is_gunicorn):
        return

    # If running via runserver without --noreload, ONLY run in the main child worker (RUN_MAIN=true),
    # otherwise the parent watcher process also launches a duplicate background scheduler.
    if is_runserver and "--noreload" not in sys.argv and os.environ.get("RUN_MAIN") != "true":
        return

    # Check CLI args and environment variable for toggling run_all.py execution
    argv_str = " ".join(sys.argv).lower()
    skip_run_all_flag = "--skip-run-all" in argv_str or "--no-run-all" in argv_str or os.environ.get("RUN_ALL_CRON") in ("0", "false", "no")
    enable_run_all_flag = "--run-all" in argv_str or "--enable-run-all" in argv_str or os.environ.get("RUN_ALL_CRON") in ("1", "true", "yes")

    # Enable run_all if explicitly enabled or if skip flag is not passed (defaulting to enabled, togglable via --skip-run-all or --run-all)
    should_run_all = enable_run_all_flag or (not skip_run_all_flag)

    from threading import Lock, Thread
    global _SCHEDULER_STARTED, _SCHEDULER_LOCK, _SCHEDULER_LOCK_FD
    if _SCHEDULER_LOCK is None:
        _SCHEDULER_LOCK = Lock()

    with _SCHEDULER_LOCK:
        if _SCHEDULER_STARTED:
            return
        try:
            import fcntl
            lock_fd = open("/tmp/betsy_vsin_cron.lock", "w")
            os.set_inheritable(lock_fd.fileno(), False)
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_fd.write(str(os.getpid()))
            lock_fd.flush()
            _SCHEDULER_LOCK_FD = lock_fd
        except BlockingIOError:
            print(f"[vsin-cron] Another worker/process already holds /tmp/betsy_vsin_cron.lock; skipping duplicate scheduler in PID {os.getpid()}.", flush=True)
            return
        except Exception as lock_exc:
            print(f"[vsin-cron] Warning acquiring /tmp/betsy_vsin_cron.lock: {lock_exc}", flush=True)
        _SCHEDULER_STARTED = True

    def _worker():
        import time
        import math
        import subprocess
        from zoneinfo import ZoneInfo
        from datetime import datetime, timedelta

        status_str = "ENABLED" if should_run_all else "DISABLED"
        deep_think_live = os.getenv("DEEP_THINK_HALFTIME", "0").strip().lower() in ("1", "true", "yes")
        ht_status = "LIVE" if deep_think_live else "DRY-RUN (default)"
        print(f"[vsin-cron] Background 15-minute refresh scheduler started (run_all.py: {status_str}, deep_think_halftime: {ht_status}).")
        repo_dir = Path(settings.BASE_DIR).resolve().parent
        run_all_script = repo_dir / "run_all.py"
        last_morning_sweep_date = None

        while True:
            cycle_start = time.time()
            slot_boundary = (math.floor(cycle_start / 900.0) + 1) * 900.0

            if str(repo_dir) not in sys.path:
                sys.path.insert(0, str(repo_dir))

            now_est = datetime.now(ZoneInfo("America/New_York"))
            hourly_chrome_started = False
            try:
                from chrome_hourly_lifecycle import (
                    ensure_chrome_shutdown_when_inactive,
                    is_vsin_hourly_mode_enabled,
                    should_trigger_hourly_chrome_slot,
                    shutdown_chrome_after_hourly_run,
                    start_chrome_and_load_julian_cookies,
                )
                hourly_mode = is_vsin_hourly_mode_enabled()
                trigger_hourly = should_trigger_hourly_chrome_slot(now_est)
            except Exception as hl_exc:
                print(f"[vsin-cron] Warning loading chrome_hourly_lifecycle: {hl_exc}", flush=True)
                hourly_mode = False
                trigger_hourly = False

            try:
                if hourly_mode:
                    if trigger_hourly:
                        slot_tag = f"{now_est.hour:02d}{(now_est.minute // 15) * 15:02d}"
                        print(
                            f"[vsin-cron] ⏰ 15-Minute VSiN/Chrome slot ({now_est.strftime('%I:%M %p %Z')}): "
                            f"Checking Chrome health (business as normal; auto-failover via 8PROXY + alternate cookie only on issue)...",
                            flush=True,
                        )
                        hourly_chrome_started = start_chrome_and_load_julian_cookies(
                            caller=f"vsin_cron_{slot_tag}",
                            ensure_main_tabs=False,
                        )
                    else:
                        ensure_chrome_shutdown_when_inactive()
                        print(
                            f"[vsin-cron] ⏸️ VSiN Chrome window inactive at {now_est.strftime('%I:%M %p %Z')} "
                            f"(overnight break 2:00 AM - 7:00 AM EST).",
                            flush=True,
                        )

                # Dedicated 7:00 AM EST morning finalization sweep for yesterday's games
                try:
                    now_est = datetime.now(ZoneInfo("America/New_York"))
                    if now_est.hour == 7 and last_morning_sweep_date != now_est.date():
                        yesterday = now_est.date() - timedelta(days=1)
                        print(f"[vsin-cron] 🌅 7:00 AM EST Morning Sweep: Finalizing and grading scores for yesterday ({yesterday})...", flush=True)
                        try:
                            import archive_unlinked_tennis as aut
                            aut.archive_unlinked_tennis(verbose=True)
                        except Exception as aut_err:
                            print(f"[vsin-cron] Tennis archive error: {aut_err}", flush=True)

                        import update_live_scores as uls
                        uls.update_live_scores(sport="ALL", target_date=yesterday, force=False, only_started=False, no_agy=True)
                        uls.grade_ungraded_finished_games(target_dates=[yesterday, now_est.date()])
                        if uls.has_unconfirmed_start_times(target_date=now_est.date()):
                            print(f"[vsin-cron] 🌅 7:00 AM EST Morning Sweep: Syncing unconfirmed start times for today ({now_est.date()})...", flush=True)
                            uls.update_live_scores(sport="ALL", target_date=now_est.date(), sync_all=True, no_agy=True)
                        last_morning_sweep_date = now_est.date()
                        print(f"[vsin-cron] ✅ 7:00 AM EST Morning Sweep completed.", flush=True)
                except Exception as exc:
                    print(f"[vsin-cron] ⚠️ 7:00 AM Morning Sweep error: {exc}", flush=True)

                # At 7:00 AM EST, run the morning run_all.py data load FIRST right after starting Chrome & loading julian_cookies
                ran_run_all_this_cycle = False
                if should_run_all and run_all_script.exists() and hourly_chrome_started and now_est.hour == 7:
                    try:
                        print("[vsin-cron] 🌅 Running 7:00 AM morning run_all_monitors_task (force_morning=True)...", flush=True)
                        from .tasks import run_all_monitors_task
                        task_res = run_all_monitors_task.enqueue(force_morning=True)
                        res_val = getattr(task_res, "result", None)
                        ran_run_all_this_cycle = True
                        print(f"[vsin-cron] 🌅 7:00 AM run_all_monitors_task completed: status={task_res.status}, result={res_val}", flush=True)
                    except Exception as exc:
                        print(f"[vsin-cron] 7:00 AM run_all task error: {exc}", flush=True)

                # VSiN Picks (throttled: every 2.5h pre-slate, every 1h when bulk of games are on; never posted to #ai-service-plays)
                try:
                    now_est = datetime.now(ZoneInfo("America/New_York"))
                    if is_vsin_paused():
                        print("[vsin-cron] VSiN requests currently PAUSED. Skipping picks refresh.", flush=True)
                    elif not is_vsin_picks_active_hours(now_est):
                        print(f"[vsin-cron] Overnight break window (2:00 AM - 7:00 AM EST). Current time {now_est.strftime('%I:%M %p %Z')} is on break. Skipping VSiN picks refresh.", flush=True)
                    else:
                        vsin_res = refresh_vsin_picks_with_slack(post_to_slack=False, random_sleep=False, force=False)
                        if isinstance(vsin_res, dict) and vsin_res.get("status") == "throttled":
                            try:
                                if str(repo_dir) not in sys.path:
                                    sys.path.insert(0, str(repo_dir))
                                from sicscore_picks import run_sicscore_picks_monitor
                                sic_channel = os.getenv("SICSCORE_SLACK_CHANNEL", "sicsports")
                                run_sicscore_picks_monitor(channel=sic_channel, dry_run=False)
                            except Exception as sic_exc:
                                print(f"[vsin-cron] SICScore picks monitor warning: {sic_exc}", flush=True)
                except Exception as exc:
                    print(f"[vsin-cron] Scheduled VSiN refresh error: {exc}", flush=True)

                try:
                    backfill_script = repo_dir / "backfill_slack_claude_scores.py"
                    if backfill_script.exists():
                        print("[vsin-cron] Running scheduled Slack Claude/AI score backfill...", flush=True)
                        subprocess.run([sys.executable, str(backfill_script), "--limit", "100"], cwd=str(repo_dir), timeout=90, check=False)
                except Exception as exc:
                    print(f"[vsin-cron] Scheduled Slack Claude backfill error: {exc}", flush=True)

                try:
                    import update_live_scores as uls
                    now_est = datetime.now(ZoneInfo("America/New_York"))
                    today_date = now_est.date()
                    uls_script = repo_dir / "update_live_scores.py"

                    if not should_run_all and uls.has_unconfirmed_start_times(target_date=today_date):
                        print(f"[vsin-cron] 🕒 Unconfirmed game start times detected for {today_date} -> syncing start times...", flush=True)
                        subprocess.run(
                            [sys.executable, str(uls_script), "--date", today_date.isoformat(), "--sync-all", "--no-agy"],
                            cwd=str(repo_dir),
                            timeout=180,
                            check=False,
                        )

                    if not should_run_all:
                        if uls.has_active_started_games():
                            print("[vsin-cron] Active started games detected -> running update_live_scores.py...", flush=True)
                            subprocess.run(
                                [sys.executable, str(uls_script), "--only-started", "--no-agy"],
                                cwd=str(repo_dir),
                                timeout=300,
                                check=False,
                            )
                        else:
                            print("[vsin-cron] No active started games (date <= NOW() and is_final != True). Skipping live score update.", flush=True)
                except Exception as exc:
                    print(f"[vsin-cron] Scheduled live scores update error: {exc}", flush=True)

                if should_run_all and run_all_script.exists() and not ran_run_all_this_cycle:
                    try:
                        print("[vsin-cron] Running scheduled run_all_monitors_task (monitors + starting-soon alerts) via Django Tasks...", flush=True)
                        from .tasks import run_all_monitors_task
                        task_res = run_all_monitors_task.enqueue()
                        res_val = getattr(task_res, "result", None)
                        print(f"[vsin-cron] Scheduled run_all_monitors_task completed: status={task_res.status}, result={res_val}", flush=True)
                    except Exception as exc:
                        print(f"[vsin-cron] Scheduled run_all task error: {exc}", flush=True)
            finally:
                if hourly_chrome_started:
                    try:
                        shutdown_chrome_after_hourly_run(
                            caller=f"vsin_cron_{now_est.hour:02d}00",
                            mark_hour_done=True,
                        )
                    except Exception as sd_exc:
                        print(f"[vsin-cron] Warning shutting down Chrome after hourly run: {sd_exc}", flush=True)

            cycle_end = time.time()
            cycle_duration = cycle_end - cycle_start
            sleep_secs = slot_boundary - cycle_end

            if sleep_secs > 0:
                next_dt_str = datetime.fromtimestamp(slot_boundary).strftime("%H:%M:%S")
                print(f"[vsin-cron] Cycle completed in {cycle_duration:.1f}s. Next cycle in {sleep_secs:.1f}s at {next_dt_str} (15m slot).", flush=True)
                time.sleep(sleep_secs)
            else:
                overrun = -sleep_secs
                print(f"[vsin-cron] Cycle overran scheduled slot by {overrun:.1f}s (duration: {cycle_duration:.1f}s). Starting next cycle immediately; subsequent cycle will align back to 15m boundary.", flush=True)

    thread = Thread(target=_worker, daemon=True, name="vsin_background_scheduler")
    thread.start()


MODEL_LABELS = {
    "all": "All Models (Composite)",
    "openai": "OpenAI",
    "gemini": "Gemini",
    "gpt_oss": "GPT-OSS 120B",
    "claude": "Claude (Opus 5.5)",
    "grok": "Grok",
    "kimi": "Kimi",
}


def build_vsin_historical_analysis(rows, selected_model="all"):
    selected_model = (selected_model or "all").lower().strip()
    if selected_model not in MODEL_LABELS:
        selected_model = "all"
    selected_model_label = MODEL_LABELS.get(selected_model, "All Models (Composite)")

    # 1. Granular Score Gradient Bins (1.0 Step Gradient)
    gradient_bins = [
        {"key": "9_10", "label": "9.0 – 10.0 (Elite Agree)", "min": 9.0, "max": 10.1, "type": "agree", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "8_9",  "label": "8.0 – 8.9 (Strong Agree)", "min": 8.0, "max": 9.0,  "type": "agree", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "7_8",  "label": "7.0 – 7.9 (Moderate Agree)", "min": 7.0, "max": 8.0, "type": "agree", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "6_7",  "label": "6.0 – 6.9 (Lean Agree)", "min": 6.0, "max": 7.0, "type": "agree", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "5_6",  "label": "5.0 – 5.9 (Neutral / Slight Agree)", "min": 5.0, "max": 6.0, "type": "neutral", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "4_5",  "label": "4.0 – 4.9 (Neutral / Slight Fade)", "min": 4.0, "max": 5.0, "type": "neutral", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "3_4",  "label": "3.0 – 3.9 (Lean Fade)", "min": 3.0, "max": 4.0, "type": "fade", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "2_3",  "label": "2.0 – 2.9 (Moderate Fade)", "min": 2.0, "max": 3.0, "type": "fade", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "lt_2", "label": "< 2.0 (Elite Fade)", "min": 0.0, "max": 2.0, "type": "fade", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
    ]

    # 2. Cumulative Actionable Cutoffs
    cumulative_thresholds = [
        {"key": "gte_85", "label": "Score ≥ 8.5 (Elite Agree)", "op": ">=", "val": 8.5, "type": "agree", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "gte_80", "label": "Score ≥ 8.0 (Strong Agree)", "op": ">=", "val": 8.0, "type": "agree", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "gte_75", "label": "Score ≥ 7.5 (Standard Agree)", "op": ">=", "val": 7.5, "type": "agree", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "gte_70", "label": "Score ≥ 7.0 (Moderate Agree)", "op": ">=", "val": 7.0, "type": "agree", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "gte_60", "label": "Score ≥ 6.0 (Lean Agree)", "op": ">=", "val": 6.0, "type": "agree", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "lte_30", "label": "Score ≤ 3.0 (Lean Fade)", "op": "<=", "val": 3.0, "type": "fade", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "lte_25", "label": "Score ≤ 2.5 (Standard Fade)", "op": "<=", "val": 2.5, "type": "fade", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
        {"key": "lte_20", "label": "Score ≤ 2.0 (Elite Fade)", "op": "<=", "val": 2.0, "type": "fade", "total": 0, "wins": 0, "losses": 0, "pushes": 0},
    ]

    experts_map = {}
    models_map = {
        "all": {"key": "all", "label": "All Models (Composite)", "total": 0, "agree_w": 0, "agree_l": 0, "fade_w": 0, "fade_l": 0, "wins": 0, "losses": 0, "pushes": 0},
        "openai": {"key": "openai", "label": "OpenAI", "total": 0, "agree_w": 0, "agree_l": 0, "fade_w": 0, "fade_l": 0, "wins": 0, "losses": 0, "pushes": 0},
        "gemini": {"key": "gemini", "label": "Gemini", "total": 0, "agree_w": 0, "agree_l": 0, "fade_w": 0, "fade_l": 0, "wins": 0, "losses": 0, "pushes": 0},
        "gpt_oss": {"key": "gpt_oss", "label": "GPT-OSS 120B", "total": 0, "agree_w": 0, "agree_l": 0, "fade_w": 0, "fade_l": 0, "wins": 0, "losses": 0, "pushes": 0},
        "claude": {"key": "claude", "label": "Claude Opus 5.5", "total": 0, "agree_w": 0, "agree_l": 0, "fade_w": 0, "fade_l": 0, "wins": 0, "losses": 0, "pushes": 0},
        "grok": {"key": "grok", "label": "Grok 4.6", "total": 0, "agree_w": 0, "agree_l": 0, "fade_w": 0, "fade_l": 0, "wins": 0, "losses": 0, "pushes": 0},
    }

    for row in rows:
        result = (row.get("result_label") or "").upper()
        if not result or result not in {"WIN", "LOSS", "PUSH"}:
            continue

        # Extract provider scores mapping for this row
        providers_dict = {}
        for p in row.get("providers", []):
            pkey = (p.get("key") or "").lower()
            if not pkey:
                plabel = (p.get("label") or "").lower()
                for mk in models_map:
                    if mk != "all" and (mk in plabel or plabel.startswith(mk)):
                        pkey = mk
                        break
            pscore = valid_score(p.get("score"))
            if pkey and pscore is not None:
                providers_dict[pkey] = pscore

        # Composite score
        avg_score = row.get("average_score")
        if avg_score is not None:
            providers_dict["all"] = float(avg_score)

        # Track model leaderboard stats
        for mkey, mgroup in models_map.items():
            mscore = providers_dict.get(mkey)
            if mscore is None:
                continue
            mgroup["total"] += 1
            if result == "WIN":
                mgroup["wins"] += 1
            elif result == "LOSS":
                mgroup["losses"] += 1
            else:
                mgroup["pushes"] += 1

            if mscore >= 7.5:
                if result == "WIN":
                    mgroup["agree_w"] += 1
                elif result == "LOSS":
                    mgroup["agree_l"] += 1
            elif mscore <= 2.5:
                if result == "LOSS":
                    mgroup["fade_w"] += 1
                elif result == "WIN":
                    mgroup["fade_l"] += 1

        # Track expert stats
        expert = row.get("expert_name") or "Unknown Expert"
        if expert not in experts_map:
            experts_map[expert] = {"name": expert, "total": 0, "wins": 0, "losses": 0, "pushes": 0}
        exp_group = experts_map[expert]
        exp_group["total"] += 1
        if result == "WIN":
            exp_group["wins"] += 1
        elif result == "LOSS":
            exp_group["losses"] += 1
        else:
            exp_group["pushes"] += 1

        # Evaluate target score for the currently selected model
        target_score = providers_dict.get(selected_model)
        if target_score is None:
            continue

        # 1. Add to binned gradient
        for bin_obj in gradient_bins:
            if bin_obj["min"] <= target_score < bin_obj["max"]:
                bin_obj["total"] += 1
                if result == "WIN":
                    bin_obj["wins"] += 1
                elif result == "LOSS":
                    bin_obj["losses"] += 1
                else:
                    bin_obj["pushes"] += 1
                break

        # 2. Add to cumulative thresholds
        for cum_obj in cumulative_thresholds:
            matches_cum = (target_score >= cum_obj["val"]) if cum_obj["op"] == ">=" else (target_score <= cum_obj["val"])
            if matches_cum:
                cum_obj["total"] += 1
                if result == "WIN":
                    cum_obj["wins"] += 1
                elif result == "LOSS":
                    cum_obj["losses"] += 1
                else:
                    cum_obj["pushes"] += 1

    def calc_win_pct(item):
        decided = item["wins"] + item["losses"]
        item["win_pct"] = f"{(item['wins'] / decided * 100):.1f}%" if decided > 0 else "-"
        item["fade_win_pct"] = f"{(item['losses'] / decided * 100):.1f}%" if decided > 0 else "-"
        item["is_positive"] = (item["wins"] > item["losses"]) if decided > 0 else False
        return item

    gradient_list = [calc_win_pct(v) for v in gradient_bins]
    cumulative_list = [calc_win_pct(v) for v in cumulative_thresholds]
    expert_list = sorted([calc_win_pct(v) for v in experts_map.values()], key=lambda x: x["total"], reverse=True)

    # Format model list
    model_list = []
    for k, v in models_map.items():
        decided = v["wins"] + v["losses"]
        v["win_pct"] = f"{(v['wins'] / decided * 100):.1f}%" if decided > 0 else "-"
        agree_dec = v["agree_w"] + v["agree_l"]
        v["agree_pct"] = f"{(v['agree_w'] / agree_dec * 100):.1f}%" if agree_dec > 0 else "-"
        v["agree_record"] = f"{v['agree_w']}-{v['agree_l']}"
        fade_dec = v["fade_w"] + v["fade_l"]
        v["fade_pct"] = f"{(v['fade_w'] / fade_dec * 100):.1f}%" if fade_dec > 0 else "-"
        v["fade_record"] = f"{v['fade_w']}-{v['fade_l']}"
        v["is_active"] = (k == selected_model)
        if v["total"] > 0 or k == "all":
            model_list.append(v)

    return {
        "selected_model": selected_model,
        "selected_model_label": selected_model_label,
        "gradient_bins": gradient_list,
        "cumulative_thresholds": cumulative_list,
        "experts": expert_list,
        "models": model_list,
    }


VSIN_MLB_MAP = {
    'NYM': 'New York Mets', 'METS': 'New York Mets',
    'ATL': 'Atlanta Braves', 'BRAVES': 'Atlanta Braves',
    'PHI': 'Philadelphia Phillies', 'PHILLIES': 'Philadelphia Phillies',
    'WSH': 'Washington Nationals', 'WAS': 'Washington Nationals', 'NATIONALS': 'Washington Nationals', 'NATS': 'Washington Nationals',
    'MIA': 'Miami Marlins', 'MARLINS': 'Miami Marlins',
    'CHC': 'Chicago Cubs', 'CUBS': 'Chicago Cubs',
    'MIL': 'Milwaukee Brewers', 'BREWERS': 'Milwaukee Brewers',
    'STL': 'St. Louis Cardinals', 'CARDINALS': 'St. Louis Cardinals',
    'CIN': 'Cincinnati Reds', 'REDS': 'Cincinnati Reds',
    'PIT': 'Pittsburgh Pirates', 'PIRATES': 'Pittsburgh Pirates',
    'LAD': 'Los Angeles Dodgers', 'LA': 'Los Angeles Dodgers', 'DODGERS': 'Los Angeles Dodgers',
    'SD': 'San Diego Padres', 'SDG': 'San Diego Padres', 'PADRES': 'San Diego Padres',
    'SF': 'San Francisco Giants', 'SFO': 'San Francisco Giants', 'GIANTS': 'San Francisco Giants',
    'ARI': 'Arizona Diamondbacks', 'DIAMONDBACKS': 'Arizona Diamondbacks', 'DBACKS': 'Arizona Diamondbacks', 'D-BACKS': 'Arizona Diamondbacks',
    'COL': 'Colorado Rockies', 'ROCKIES': 'Colorado Rockies',
    'NYY': 'New York Yankees', 'YANKEES': 'New York Yankees',
    'BAL': 'Baltimore Orioles', 'ORIOLES': 'Baltimore Orioles',
    'BOS': 'Boston Red Sox', 'RED SOX': 'Boston Red Sox',
    'TB': 'Tampa Bay Rays', 'TAM': 'Tampa Bay Rays', 'RAYS': 'Tampa Bay Rays',
    'TOR': 'Toronto Blue Jays', 'BLUE JAYS': 'Toronto Blue Jays', 'JAYS': 'Toronto Blue Jays',
    'CLE': 'Cleveland Guardians', 'GUARDIANS': 'Cleveland Guardians',
    'MIN': 'Minnesota Twins', 'TWINS': 'Minnesota Twins',
    'DET': 'Detroit Tigers', 'TIGERS': 'Detroit Tigers',
    'CWS': 'Chicago White Sox', 'CHW': 'Chicago White Sox', 'WHITE SOX': 'Chicago White Sox',
    'KC': 'Kansas City Royals', 'KCR': 'Kansas City Royals', 'ROYALS': 'Kansas City Royals',
    'HOU': 'Houston Astros', 'ASTROS': 'Houston Astros',
    'TEX': 'Texas Rangers', 'RANGERS': 'Texas Rangers',
    'SEA': 'Seattle Mariners', 'MARINERS': 'Seattle Mariners',
    'OAK': 'Oakland Athletics', 'ATH': 'Oakland Athletics', 'ATHLETICS': 'Oakland Athletics',
    'LAA': 'Los Angeles Angels', 'ANGELS': 'Los Angeles Angels'
}


def is_prop_pick(pick_text, is_prop_flag=False):
    pt = (pick_text or "").strip()
    if not pt:
        return bool(is_prop_flag)
    if re.search(r"\*?(?:BOLT|JOLT)\*?\s*[\d.]+%\s*Edge|\[DK\s", pt, re.I):
        return True
    if re.search(
        r'\[\s*(total bases|strikeouts|pitching outs|walks|hits|home runs|earned runs|h\+r\+rbi|runs|rbis?|'
        r'points|rebounds|assists|3-pointers|made threes|threes|pts\+reb\+ast|pts\+reb|pts\+ast|reb\+ast|steals|blocks|turnovers|'
        r'passing yards|rushing yards|receiving yards|receptions|pass completions|pass attempts|rush attempts|passing tds|touchdowns|'
        r'shots on goal|saves|goals|blocked shots|first inning|1st inning|nrfi|yrfi)\b',
        pt,
        re.I,
    ):
        return True
    if re.search(r'^[A-Za-z\s.\'-]+\s*\([A-Za-z0-9\s.\'-]+\)\s*(?:OVER|UNDER)', pt, re.I):
        return True
    if not re.search(r'\b(at|vs\.?|@)\b', pt, re.I) and re.search(r'^[A-Za-z][A-Za-z\s.\'-]{2,35}\s+(?:OVER|UNDER|[OU]\d+(?:\.\d+)?)\b', pt, re.I):
        return True
    if is_prop_flag:
        if re.search(r'\b(at|vs\.?|@)\b', pt, re.I) and (re.search(r'\b(under|over)\s*\(\d+(\.5)?\)', pt, re.I) or re.search(r'money\s*line', pt, re.I)):
            return False
        return True
    return False


def norm_team_vsin(t):
    if not t:
        return ''
    t_clean = re.sub(r'\[.*?\]', '', t).strip()
    if t_clean.upper() in VSIN_MLB_MAP:
        t = VSIN_MLB_MAP[t_clean.upper()]
    nfkd = unicodedata.normalize('NFKD', t)
    t_noacc = ''.join([c for c in nfkd if not unicodedata.combining(c)])
    return re.sub(r'[^a-z0-9]', '', t_noacc.lower())


def match_person_names_vsin(n1, n2):
    def norm_p(name):
        if not name:
            return ''
        nfkd = unicodedata.normalize('NFKD', re.sub(r'\[.*?\]|\(.*?\)', '', name))
        clean = ''.join([c for c in nfkd if not unicodedata.combining(c)])
        words = [w.lower() for w in re.findall(r'[A-Za-z]+', clean) if len(w) >= 2]
        return ' '.join(words)
    norm1, norm2 = norm_p(n1), norm_p(n2)
    if not norm1 or not norm2:
        return False
    if norm1 == norm2:
        return True
    w1, w2 = set(norm1.split()), set(norm2.split())
    if len(w1) >= 1 and len(w2) >= 1:
        if list(w1)[-1] == list(w2)[-1]:
            return True
    return False


def resolve_pick_analysis_target(pick_text, is_prop=False, game_ctx=None):
    """
    Resolves a VSiN pick to its target market ('moneyline', 'spread', 'total')
    and pick selection ('home', 'away', 'over', 'under').
    Returns (market, pick, is_prop).
    """
    if is_prop:
        return None, None, True

    pt = pick_text or ""
    clean = re.sub(r'\[(.*?)\]\(/propicks/game/\?[^)]+\)', r'\1', pt)
    clean = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', clean)
    clean = re.sub(r'\(/propicks/game/\?[^)]+\)', '', clean)
    clean = re.sub(r'\[\s*\d+(?:\.\d+)?\s+units?\s*\]', '', clean, flags=re.I).strip()

    # Game Total check
    if re.search(r'\b(over|under)\b', clean, re.I) and ('total' in clean.lower() or 'sets' in clean.lower() or re.search(r'\b(over|under)\s*\(?\d', clean, re.I)):
        pick = 'over' if re.search(r'\bover\b', clean, re.I) else 'under'
        return 'total', pick, False

    # Market check
    market = 'moneyline'
    if re.search(r'spread|run\s*line|puck\s*line|\([+-]\d+\.?\d*\s*sets?\)', clean, re.I):
        market = 'spread'
    elif re.search(r'money\s*line|\bml\b', clean, re.I):
        market = 'moneyline'
    elif re.search(r'\([+-]\d+(\.5)?\)', clean):
        market = 'spread'

    pick = 'home'
    if not game_ctx:
        return market, pick, False

    home = game_ctx.get('home_team') or ''
    away = game_ctx.get('away_team') or ''

    # Extract candidate target string before the first (+ / (- line/odds group,
    # supporting ASCII hyphen (-), en-dash (–), and em-dash (—) separators.
    m = re.search(r'[-\u2013\u2014]\s*([A-Za-z0-9\s/.\'\-]+?)\s*\(\s*[+-]', clean)
    if not m:
        m = re.search(r'([A-Za-z0-9\s/.\'\-]+?)\s*\(\s*[+-]', clean)
    target = re.split(r'\s+[-\u2013\u2014]\s+', m.group(1))[-1].strip() if m else clean

    def team_matches(cand, full):
        if not cand or not full:
            return False
        c_low, f_low = cand.lower().strip(), full.lower().strip()
        if c_low == f_low:
            return True
        c_mapped = VSIN_MLB_MAP.get(c_low.upper(), cand)
        f_mapped = VSIN_MLB_MAP.get(f_low.upper(), full)
        if c_mapped.lower() == f_mapped.lower():
            return True
        if norm_team_vsin(cand) and norm_team_vsin(cand) in norm_team_vsin(full):
            return True
        if match_person_names_vsin(cand, full):
            return True
        tokens = [w for w in re.findall(r'[a-z]+', c_low) if len(w) > 2]
        if any(t in f_low for t in tokens):
            return True
        return False

    def last_team_pos(text_val, full):
        if not text_val or not full:
            return -1
        t_low = text_val.lower()
        candidates = {full.lower().strip()}
        nm = norm_team_vsin(full)
        if nm:
            candidates.add(nm.lower())
        for tok in re.findall(r'[a-z]+', full.lower()):
            if len(tok) > 2:
                candidates.add(tok)
        best = -1
        for c in candidates:
            if c:
                idx = t_low.rfind(c)
                if idx > best:
                    best = idx
        return best

    h_match = team_matches(target, home)
    a_match = team_matches(target, away)

    if a_match and not h_match:
        pick = 'away'
    elif h_match and not a_match:
        pick = 'home'
    else:
        resolved = False
        # Disambiguate when VSiN repeats the matchup header before the picked team, e.g.:
        # "Giants at Eagles Giants (-3) (-120) at Eagles" or "Rams at Commanders Commanders (+6) (-113) vs Rams"
        post_m = re.search(r'(?:\(\s*[+-][^)]+\)\s*)+(?:at|vs\.?|@)\s+([A-Za-z0-9\s/.\'\-]+)', clean, re.I)
        if post_m:
            opp = re.sub(
                r'(?:1st|2nd|3rd|4th|first|second)\s+(?:half|quarter|period|set).*$',
                '',
                post_m.group(1),
                flags=re.I,
            ).strip()
            opp_is_home = team_matches(opp, home)
            opp_is_away = team_matches(opp, away)
            if opp_is_home and not opp_is_away:
                pick = 'away'
                resolved = True
            elif opp_is_away and not opp_is_home:
                pick = 'home'
                resolved = True

        if not resolved and m and h_match and a_match:
            h_pos = last_team_pos(target, home)
            a_pos = last_team_pos(target, away)
            if a_pos > h_pos:
                pick = 'away'
                resolved = True
            elif h_pos > a_pos:
                pick = 'home'
                resolved = True

        if not resolved:
            if ' at ' in clean.lower():
                p_parts = re.split(r'\s+at\s+', clean, flags=re.I)
                if len(p_parts) == 2:
                    if team_matches(p_parts[0], away):
                        pick = 'away'
                    elif team_matches(p_parts[1], home):
                        pick = 'away'
                    else:
                        pick = 'home'
                else:
                    pick = 'home'
            else:
                pick = 'home'

    return market, pick, False


def build_row(markdown_row, db_pick=None, game_ctx=None):
    from datetime import datetime
    db_result = result_from_db(getattr(db_pick, "result", None)) if db_pick else ""
    result_label_value = markdown_row.get("result_label") or db_result
    row = {
        "pick_text": "",
        "expert_name": "",
        "sport": "",
        "show_name": "",
        "event_date": "",
        "event_time": "",
        **markdown_row,
        "db_backed": db_pick is not None,
        "source": "DB + Markdown" if db_pick and markdown_row else ("DB" if db_pick else "Markdown"),
        "providers": provider_rows(db_pick),
        "average_score": getattr(db_pick, "average_score", None) if db_pick else None,
        "created_at": getattr(db_pick, "created_at", None) if db_pick else None,
    }
    if db_pick:
        db_mid = getattr(db_pick, "mid", None)
        db_gameid = getattr(db_pick, "vsingameid", None)
        db_sport = getattr(db_pick, "sport", None)
        db_expert = getattr(db_pick, "expert_name", None)
        db_pick_text = getattr(db_pick, "pick_text", None)
        db_sd_id = getattr(db_pick, "sports_data_id", None)
        db_prop = getattr(db_pick, "prop", None)
        db_summary = getattr(db_pick, "ai_summary", None)

        if db_mid:
            row["mid"] = db_mid
        if db_gameid:
            row["vsingameid"] = db_gameid
        if db_sport:
            row["sport"] = db_sport.upper()
        if db_expert:
            row["expert_name"] = db_expert
        if db_pick_text:
            row["pick_text"] = db_pick_text
        if db_sd_id:
            row["sports_data_id"] = db_sd_id
        if db_prop is not None:
            row["is_prop"] = bool(db_prop)
        if db_summary:
            row["ai_summary"] = db_summary

        row["score_openai"] = getattr(db_pick, "score_openai", None)
        row["score_claude"] = getattr(db_pick, "score_claude", None)
        row["score_gemini"] = getattr(db_pick, "score_gemini", None)
        row["score_50_50"] = getattr(db_pick, "score_50_50", None)
        for p_attr in (
            "prop_source", "player_name", "prop_stat_type", "prop_direction", "prop_line",
            "pk_prop_market_id", "pk_prop_line", "pk_over_picks", "pk_under_picks", "pk_total_picks",
            "pk_over_pct", "pk_under_pct", "pk_crowd_delta", "pk_over_odds", "pk_under_odds",
            "dk_prop_line", "dk_prop_odds", "dk_consensus_line", "dk_line_diff", "dk_edge_pct",
        ):
            val = getattr(db_pick, p_attr, None)
            if val is not None:
                row[p_attr] = val

    # Ensure event_date and event_time are populated
    if row.get("pick_text") and re.search(r"\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2}\s+[AP]M\s+ET", row.get("pick_text") or ""):
        parsed_corrupt = clean_corrupted_pick_string(row.get("pick_text"))
        if parsed_corrupt:
            row["pick_text"] = parsed_corrupt["pick_text"]
            if not row.get("expert_name") or len(str(row.get("expert_name") or "")) > 45:
                row["expert_name"] = parsed_corrupt["expert"]
            if not row.get("sport") or any(w in str(row.get("sport") or "") for w in ("WIN", "LOSS", "–", "-")):
                row["sport"] = parsed_corrupt["sport"]
            if parsed_corrupt.get("is_prop"):
                row["is_prop"] = True
    if not row.get("event_date"):
        gid = row.get("vsingameid")
        if gid:
            m = re.match(r"^(\d{4})(\d{2})(\d{2})", gid)
            if m:
                row["event_date"] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    if not row.get("event_date") and game_ctx and game_ctx.get("date"):
        g_date = game_ctx["date"]
        if isinstance(g_date, datetime):
            row["event_date"] = g_date.strftime("%Y-%m-%d")
            if not row.get("event_time"):
                row["event_time"] = g_date.strftime("%I:%M %p ET").lstrip("0")
        elif isinstance(g_date, str) and len(g_date) >= 10:
            row["event_date"] = g_date[:10]
    if not row.get("event_date") and row.get("created_at"):
        ca = row.get("created_at")
        if isinstance(ca, datetime):
            row["event_date"] = ca.strftime("%Y-%m-%d")

    raw_pt = row.get("pick_text") or ""
    clean_pt = strip_markdown_links(raw_pt)
    clean_pt = re.sub(r'\[(.*?)\]\(/propicks/game/\?[^)]+\)', r'\1', clean_pt)
    clean_pt = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', clean_pt)
    clean_pt = re.sub(r'\(/propicks/game/\?[^)]+\)', '', clean_pt).strip()
    row["clean_pick_text"] = clean_pt

    from .board import is_season_future_prop, extract_game_result_score, grade_market_outcome, check_live_covering, MARKET_SPECS, first_present

    raw_prop = row.get("is_prop", False)
    is_prop = is_prop_pick(clean_pt or raw_pt, raw_prop)
    is_future = is_season_future_prop(clean_pt or raw_pt)
    if is_future:
        row["is_future"] = True
        is_prop = True
        game_ctx = None
    row["is_prop"] = is_prop

    if game_ctx and game_ctx.get("away_team") and game_ctx.get("home_team"):
        row["away_team"] = game_ctx["away_team"]
        row["home_team"] = game_ctx["home_team"]
        row["matchup_label"] = f"{game_ctx['away_team']} @ {game_ctx['home_team']}"

    if is_prop:
        try:
            repo_root = Path(settings.BASE_DIR).resolve().parent
            if str(repo_root) not in os.sys.path:
                os.sys.path.insert(0, str(repo_root))
            from pikkit_props_store import (
                classify_prop_source,
                compute_50_50_prop_score,
                parse_pick_text_prop_details,
            )
            if row.get("score_50_50") is None:
                row["score_50_50"] = compute_50_50_prop_score(row.get("score_openai"), row.get("score_claude"))
            row["prop_source"] = classify_prop_source(
                row.get("expert_name") or "",
                clean_pt or raw_pt,
                row.get("prop_source") or "",
            )
            if not row.get("player_name") or not row.get("prop_direction") or row.get("prop_line") is None:
                parsed_p = parse_pick_text_prop_details(clean_pt or raw_pt, sport=row.get("sport") or "")
                if not row.get("player_name") and parsed_p.get("player_name"):
                    row["player_name"] = parsed_p["player_name"]
                if not row.get("prop_stat_type") and parsed_p.get("stat_type") != "other":
                    row["prop_stat_type"] = parsed_p["stat_type"]
                if not row.get("prop_direction") and parsed_p.get("direction"):
                    row["prop_direction"] = parsed_p["direction"]
                if row.get("prop_line") is None and parsed_p.get("line_value") is not None:
                    row["prop_line"] = parsed_p["line_value"]
                if row.get("dk_edge_pct") is None and parsed_p.get("bolt_edge_pct") is not None:
                    row["dk_edge_pct"] = parsed_p["bolt_edge_pct"]
        except Exception:
            pass
    row["score_50_50_label"] = score_label(row.get("score_50_50"))

    market, pick, prop_detected = resolve_pick_analysis_target(clean_pt or raw_pt, is_prop, game_ctx)
    row["analysis_market"] = market
    row["analysis_pick"] = pick

    sd_id = row.get("sports_data_id")
    if is_future:
        row["analysis_button_state"] = "prop_disabled"
        row["analysis_url"] = ""
        row["button_text"] = "Future"
    elif is_prop or prop_detected:
        has_prop_scores = (
            row.get("score_50_50") is not None
            or row.get("average_score") is not None
            or any(p.get("score") is not None or bool(p.get("text")) for p in row.get("providers", []))
        )
        if row.get("mid"):
            row["analysis_button_state"] = "active"
            try:
                row["analysis_url"] = reverse("vsin_prop_analysis_detail", args=[row["mid"]])
            except Exception:
                row["analysis_url"] = f"/vsin/{row['mid']}/analysis/"
            row["button_text"] = "View Analysis →" if has_prop_scores else "Analyze →"
        else:
            row["analysis_button_state"] = "prop_disabled"
            row["analysis_url"] = ""
            row["button_text"] = "Prop"
    elif not sd_id or not game_ctx:
        row["analysis_button_state"] = "unlinked_disabled"
        row["analysis_url"] = ""
        row["button_text"] = "No Game"
    else:
        row["analysis_button_state"] = "active"
        try:
            row["analysis_url"] = reverse("game_analysis_detail", args=[sd_id, market, pick])
        except Exception:
            row["analysis_url"] = f"/games/{sd_id}/{market}/{pick}/"
        has_scores = row.get("average_score") is not None
        row["button_text"] = "View Analysis →" if has_scores else "Analyze →"

    # 1. Get score from game_ctx if available
    score_val = ""
    if game_ctx:
        score_val = extract_game_result_score(game_ctx, market) or ""

    # 2. Fall back to markdown_row result_score if not extracted from game_ctx
    if not score_val and markdown_row.get("result_score"):
        raw_sc = markdown_row.get("result_score")
        if market == "total" and raw_sc and not str(raw_sc).lower().startswith("total"):
            score_val = f"Total: {raw_sc}"
        else:
            score_val = raw_sc

    # 3. If result_label_value is not set, but game_ctx is final, auto-grade it!
    spec = next((sp for sp in MARKET_SPECS if sp["key"] == market), None)
    line_val = first_present(game_ctx, spec["line_fields"], market) if spec and game_ctx else None
    if line_val is None and game_ctx:
        p_text = markdown_row.get("pick_text") or (getattr(db_pick, "pick_text", "") if db_pick else "") or row.get("pick_text") or ""
        if market in ("total", "team_total", "tt"):
            m = re.search(r'(?:over|under)\s+([\d.]+)', p_text, re.I)
            if m:
                try:
                    line_val = float(m.group(1))
                except (ValueError, TypeError):
                    pass
        elif market == "spread":
            m = re.search(r'\(([+-]?\d+(?:\.\d+)?)\)', p_text)
            if m:
                try:
                    line_val = float(m.group(1))
                except (ValueError, TypeError):
                    pass

    if not result_label_value and game_ctx:
        winning_side = grade_market_outcome(game_ctx, market, line_val, pick=pick)
        if winning_side:
            if winning_side.lower() == "push":
                result_label_value = "PUSH"
            elif pick and winning_side.lower() == pick.lower():
                result_label_value = "WIN"
            else:
                result_label_value = "LOSS"

    res_cls = result_class(result_label_value)

    # 4. Check for in-progress / pending covering state if unfinalized
    is_final = bool(game_ctx.get("is_final")) or str(game_ctx.get("status") or "").lower() in ("final", "finished", "completed") if game_ctx else bool(result_label_value and result_label_value != "PENDING")

    if not is_final and game_ctx and (not result_label_value or result_label_value == "PENDING"):
        result_label_value = "PENDING"
        live_status = check_live_covering(game_ctx, market, pick, line_val)
        if live_status == "covering":
            res_cls = "pending-covering"
        elif live_status == "failing":
            res_cls = "pending-failing"
        elif live_status == "neutral":
            res_cls = "pending-neutral"
        else:
            res_cls = "pending"

    row["result_label"] = result_label_value
    row["result_class"] = res_cls
    row["result_score"] = score_val
    if result_label_value:
        row["result_display"] = f"{result_label_value} ({score_val})" if score_val else result_label_value
    else:
        row["result_display"] = ""
    row["average_score_label"] = score_label(row.get("average_score"))
    match_dt = parse_match_datetime(row.get("event_date"), row.get("event_time"))
    if not match_dt and game_ctx and game_ctx.get("date") and isinstance(game_ctx["date"], datetime):
        match_dt = game_ctx["date"]
    if not match_dt and row.get("created_at") and isinstance(row["created_at"], datetime):
        match_dt = row["created_at"]
    row["match_datetime"] = match_dt
    return row


def merge_vsin_picks(markdown_rows, db_rows, games_map=None):
    from datetime import datetime
    now_dt = datetime.now()
    db_by_mid = {pick.mid: pick for pick in db_rows if getattr(pick, "mid", None) is not None}
    games_map = games_map or {}
    rows = []
    seen = set()

    for markdown_row in markdown_rows:
        mid = markdown_row.get("mid")
        db_pick = db_by_mid.get(mid)
        if mid is not None:
            seen.add(mid)
        sd_id = getattr(db_pick, "sports_data_id", None) if db_pick else markdown_row.get("sports_data_id")
        game_ctx = games_map.get(sd_id) if sd_id else None
        built = build_row(markdown_row, db_pick, game_ctx)
        if not built.get("created_at"):
            built["created_at"] = now_dt
        rows.append(built)

    for db_pick in db_rows:
        if db_pick.mid in seen:
            continue
        sd_id = getattr(db_pick, "sports_data_id", None)
        game_ctx = games_map.get(sd_id) if sd_id else None
        built = build_row({}, db_pick, game_ctx)
        # Skip historical dummy DB rows that have no pick text or expert name
        if built.get("pick_text") or built.get("expert_name"):
            rows.append(built)

    return rows


def valid_score(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def summarize_vsin_rows(rows, source_path):
    scores = []
    analyzed_count = 0
    sport_counts = {}

    for row in rows:
        sport = (row.get("sport") or "OTHER").strip().upper()
        if sport:
            sport_counts[sport] = sport_counts.get(sport, 0) + 1

        has_text = False
        for provider in row["providers"]:
            score = valid_score(provider["score"])
            if score is not None:
                scores.append(score)
            if provider["text"]:
                has_text = True
        if has_text:
            analyzed_count += 1

    avg_score = sum(scores) / len(scores) if scores else None
    sorted_sports = sorted(sport_counts.items(), key=lambda x: x[1], reverse=True)
    sport_breakdown_parts = [f"{count} {sport}" for sport, count in sorted_sports]
    sport_breakdown_label = ", ".join(sport_breakdown_parts[:4]) if sport_breakdown_parts else "None"

    return {
        "pick_count": len(rows),
        "db_backed_count": sum(1 for row in rows if row["db_backed"]),
        "analyzed_count": analyzed_count,
        "pending_count": max(0, len(rows) - analyzed_count),
        "avg_score_label": score_label(avg_score),
        "source_label": "File" if source_path else "DB",
        "sport_counts": sport_counts,
        "sport_breakdown_label": sport_breakdown_label,
    }


def add_pick_bold_encoding(text):
    t = text
    if re.search(r'2 unit', t, re.IGNORECASE):
        t = re.sub(r'(?i)\b2\s+unit\b', '*2 unit*', t)
    if re.search(r'Somich', t, re.IGNORECASE):
        t = re.sub(r'(?i)\bSomich\b', '*Somich*', t)
    return t


def get_vsin_slack_client():
    try:
        from slack_sdk import WebClient
    except ImportError:
        return None
    token = os.environ.get("PICKALERTS_SLACK_TOKEN") or os.environ.get("SLACK_BOT_TOKEN")
    if not token:
        repo_dir = Path(settings.BASE_DIR).resolve().parent
        for fname in (".env", ".env.local", "env.txt"):
            fpath = repo_dir / fname
            if fpath.exists():
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        for line in f:
                            if "=" in line and not line.strip().startswith("#"):
                                k, v = line.strip().split("=", 1)
                                if k.strip() in ("PICKALERTS_SLACK_TOKEN", "SLACK_BOT_TOKEN"):
                                    token = v.strip().strip('"').strip("'")
                                    break
                except Exception:
                    pass
            if token:
                break
    if token:
        return WebClient(token=token)
    return None


def get_vsin_chrome_headers():
    """
    Returns realistic modern Google Chrome browser headers to avoid detection as a headless bot.
    Includes full Client Hints (sec-ch-ua), navigation fetch metadata (Sec-Fetch-*),
    platform, and standard headers for macOS Chrome.
    """
    return {
        "Host": "data.vsin.com",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-User": "?1",
        "Sec-Fetch-Dest": "document",
        "sec-ch-ua": '"Google Chrome";v="153", "Chromium";v="153", "Not?A_Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"macOS"',
        "Referer": "https://data.vsin.com/",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "max-age=0",
        "Priority": "u=0, i",
    }


def get_vsin_propicks_poll_interval(repo_dir: Path, now_est=None) -> tuple[int, str, float]:
    """
    Determines the polling interval for VSiN ProPicks (`https://data.vsin.com/propicks/active/?`):
    - Until the bulk of the day's games are on: once every 2.5 hours (9000s / 150m).
    - Once the bulk of the day's games are on: once every 1 hour (3600s / 60m).
    Also returns the unix timestamp of the most recent ProPicks fetch from disk.
    """
    import time
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import psycopg2

    now_est = now_est or datetime.now(ZoneInfo("America/New_York"))
    interval_secs = 9000  # Default: 2.5 hours (between 2 and 3 hours)
    reason = "pre-slate / off-peak (2.5h interval)"

    try:
        db_dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
        conn = psycopg2.connect(db_dsn)
        cur = conn.cursor()
        cur.execute(
            """
            SELECT
                COUNT(*) AS total_games,
                COUNT(*) FILTER (
                    WHERE date <= (%s::timestamp + interval '45 minutes')
                      AND date >= (%s::timestamp - interval '4 hours')
                      AND COALESCE(is_final, FALSE) = FALSE
                ) AS active_or_soon,
                COUNT(*) FILTER (
                    WHERE date <= (%s::timestamp + interval '30 minutes')
                ) AS started_or_imminent
            FROM sports.data
            WHERE date::date = %s::date
              AND date::time != '00:00:00'
            """,
            (
                now_est.replace(tzinfo=None),
                now_est.replace(tzinfo=None),
                now_est.replace(tzinfo=None),
                now_est.date(),
            ),
        )
        row = cur.fetchone()
        cur.close()
        conn.close()
        if row:
            total_games = int(row[0] or 0)
            active_or_soon = int(row[1] or 0)
            started_or_imminent = int(row[2] or 0)
            frac_started = (started_or_imminent / total_games) if total_games > 0 else 0.0
            if total_games > 0 and (
                active_or_soon >= max(6, int(total_games * 0.25))
                or (0.30 <= frac_started <= 0.90 and active_or_soon >= 4)
            ):
                interval_secs = 3600
                reason = f"bulk of slate active ({active_or_soon}/{total_games} live/starting, 1h interval)"
            else:
                interval_secs = 9000
                reason = f"pre-bulk/off-peak ({active_or_soon}/{total_games} live/starting, 2.5h interval)"
    except Exception:
        pass

    last_ts = 0.0
    marker_file = repo_dir / "todays_splits" / "vsin_propicks_last_refreshed.json"
    if marker_file.is_file():
        try:
            data = json.loads(marker_file.read_text(encoding="utf-8"))
            last_ts = max(last_ts, float(data.get("timestamp") or 0.0))
        except Exception:
            pass
    for candidate in (
        repo_dir / "todays_splits" / "vsin.picks.html.gz",
        repo_dir / "todays_splits" / "vsin.picks.html",
    ):
        if candidate.is_file():
            try:
                last_ts = max(last_ts, candidate.stat().st_mtime)
            except Exception:
                pass

    return interval_secs, reason, last_ts


def record_vsin_propicks_refreshed(repo_dir: Path) -> None:
    import time
    from datetime import datetime
    from zoneinfo import ZoneInfo

    marker_file = repo_dir / "todays_splits" / "vsin_propicks_last_refreshed.json"
    try:
        marker_file.parent.mkdir(parents=True, exist_ok=True)
        marker_file.write_text(
            json.dumps(
                {
                    "timestamp": time.time(),
                    "refreshed_at": datetime.now(ZoneInfo("America/New_York")).isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass


def refresh_vsin_picks_with_slack(post_to_slack=False, random_sleep=False, min_sleep=60, max_sleep=300, force=False):
    """
    Refreshes VSiN picks by downloading latest active picks, converting to markdown,
    and storing/updating picks in temp.picks database table.
    - Never posts VSiN picks to #ai-service-plays unless VSIN_POST_TO_AI_SERVICE_PLAYS=1.
    - Throttled to once every 2.5 hours before the bulk of the day's games are on,
      and once every 1 hour when the bulk of the games are on (unless force=True).
    """
    # Never post VSiN expert picks to #ai-service-plays unless explicitly enabled via env
    if os.environ.get("VSIN_POST_TO_AI_SERVICE_PLAYS", "0").strip().lower() not in ("1", "true", "yes"):
        post_to_slack = False

    if is_vsin_paused():
        print("[vsin] Requests temporarily PAUSED until 4:28 AM EDT (throttled). Aborting pick refresh.", flush=True)
        return {"status": "paused", "message": "VSiN requests temporarily paused until 4:28 AM EDT"}

    if not force and not is_vsin_picks_active_hours():
        from zoneinfo import ZoneInfo
        from datetime import datetime
        now_est = datetime.now(ZoneInfo("America/New_York"))
        print(f"[vsin] Overnight break window (2:00 AM - 7:00 AM EST). Current time {now_est.strftime('%I:%M %p %Z')} is on break. Skipping picks refresh.", flush=True)
        return {"status": "overnight_break", "message": "VSiN picks polling paused between 2:00 AM and 7:00 AM EST"}

    import subprocess
    import sys
    import time
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    import psycopg2

    repo_dir = Path(settings.BASE_DIR).resolve().parent
    today_str = datetime.now().strftime("%Y-%m-%d")
    picks_filename = f"selenium/vsin.picks"
    os.makedirs(repo_dir / "selenium", exist_ok=True)
    os.makedirs(repo_dir / "todays_splits", exist_ok=True)

    if not force:
        now_est = datetime.now(ZoneInfo("America/New_York"))
        interval_secs, interval_reason, last_fetch_ts = get_vsin_propicks_poll_interval(repo_dir, now_est=now_est)
        elapsed = time.time() - last_fetch_ts if last_fetch_ts > 0 else float("inf")
        if elapsed < interval_secs:
            rem_mins = (interval_secs - elapsed) / 60.0
            print(
                f"[vsin] ⏳ Skipping VSiN ProPicks fetch (last fetched {elapsed / 60.0:.1f}m ago; "
                f"next check in {rem_mins:.1f}m — {interval_reason}).",
                flush=True,
            )
            return {
                "status": "throttled",
                "elapsed_seconds": round(elapsed, 1),
                "interval_seconds": interval_secs,
                "reason": interval_reason,
            }

    # Random jitter sleep from 1-5 minutes (60-300 seconds) before issuing the request
    # so requests do not strictly land on the 0/15/30/45 minute mark
    should_sleep = random_sleep or os.environ.get("VSIN_RANDOM_SLEEP") in ("1", "true", "yes")
    if should_sleep:
        import random
        sleep_secs = random.randint(min_sleep, max_sleep)
        print(f"[vsin] Random delay before request: sleeping {sleep_secs}s ({sleep_secs / 60:.1f}m) to avoid fixed 0/15/30/45 timing...", flush=True)
        time.sleep(sleep_secs)

    # 1. Download VSiN picks via existing Chrome debugger session (port 9222)
    # Opens an isolated tab, fetches https://data.vsin.com/propicks/active/?, saves html, updates cookies, and closes just that tab.
    fetched_via_chrome = False
    port = int(os.environ.get("CHROME_DEBUG_PORT", 9222))
    try:
        import gzip
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.common.by import By

        chrome_options = Options()
        chrome_options.add_experimental_option("debuggerAddress", f"127.0.0.1:{port}")
        driver = webdriver.Chrome(options=chrome_options)
        original_window = driver.current_window_handle
        captcha_tripped_in_chrome = False
        try:
            try:
                from vsin_captcha_guard import (
                    check_driver_for_vsin_captcha,
                    enforce_vsin_rate_limit,
                    inspect_open_vsin_tabs_passively,
                )
                from chrome_hourly_lifecycle import (
                    ensure_vsin_auth_cookies_via_cdp,
                    failover_vsin_cookie_and_8proxy,
                )
                if inspect_open_vsin_tabs_passively(driver, caller="django/sports/vsin.py"):
                    print("[vsin] 🔄 Active VSiN block detected on open Chrome tab; switching cookie and rotating proxy via 8PROXY...", flush=True)
                    failover_vsin_cookie_and_8proxy(port=port, reason="open tab block before propicks fetch")
            except Exception:
                check_driver_for_vsin_captcha = None
                enforce_vsin_rate_limit = None
                ensure_vsin_auth_cookies_via_cdp = None
                failover_vsin_cookie_and_8proxy = None

            if enforce_vsin_rate_limit:
                enforce_vsin_rate_limit(min_interval=10.0, caller="django/sports/vsin.py (propicks)")

            print(f"[vsin] Opening isolated tab in Chrome debugger window (port {port}) for propicks...", flush=True)
            driver.switch_to.new_window("tab")
            if ensure_vsin_auth_cookies_via_cdp:
                ensure_vsin_auth_cookies_via_cdp(port=port)
            driver.get("https://data.vsin.com/propicks/active/?")
            try:
                WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, "table, .sp-table, .sp-table-wrap, a[href*='vsinexpertid']"))
                )
            except Exception:
                time.sleep(3)

            if check_driver_for_vsin_captcha and check_driver_for_vsin_captcha(
                driver,
                caller="django/sports/vsin.py (propicks)",
                context_url="https://data.vsin.com/propicks/active/?",
            ):
                if failover_vsin_cookie_and_8proxy:
                    print("[vsin] 🚨 Issue on propicks fetch; failing over cookie + 8PROXY and retrying once...", flush=True)
                    failover_vsin_cookie_and_8proxy(port=port, reason="propicks fetch challenge/block")
                    if ensure_vsin_auth_cookies_via_cdp:
                        ensure_vsin_auth_cookies_via_cdp(port=port)
                    if enforce_vsin_rate_limit:
                        enforce_vsin_rate_limit(min_interval=10.0, caller="django/sports/vsin.py (propicks retry)")
                    driver.get("https://data.vsin.com/propicks/active/?")
                    try:
                        WebDriverWait(driver, 10).until(
                            EC.presence_of_element_located((By.CSS_SELECTOR, "table, .sp-table, .sp-table-wrap, a[href*='vsinexpertid']"))
                        )
                    except Exception:
                        time.sleep(3)
                if check_driver_for_vsin_captcha(
                    driver,
                    caller="django/sports/vsin.py (propicks)",
                    context_url="https://data.vsin.com/propicks/active/?",
                ):
                    captcha_tripped_in_chrome = True
                    return {"status": "paused_captcha", "picks_imported": 0}

            page_src = driver.page_source
            if page_src and ("<table" in page_src.lower() or "vsinexpertid=" in page_src.lower() or "sp-table" in page_src.lower()):
                page_bytes = page_src.encode("utf-8")
                html_dest = repo_dir / "todays_splits" / "vsin.picks.html"
                gz_dest = repo_dir / "todays_splits" / "vsin.picks.html.gz"
                html_dest.write_bytes(page_bytes)
                with gzip.open(gz_dest, "wb") as gz_f:
                    gz_f.write(page_bytes)

                html_src = repo_dir / f"{picks_filename}.html"
                gz_src = repo_dir / f"{picks_filename}.html.gz"
                html_src.write_bytes(page_bytes)
                with gzip.open(gz_src, "wb") as gz_f:
                    gz_f.write(page_bytes)

                fetched_via_chrome = True
                record_vsin_propicks_refreshed(repo_dir)
                print(f"[vsin] Fetched active picks via Chrome debugger tab ({len(page_bytes):,} bytes).", flush=True)
        finally:
            try:
                driver.close()
                if original_window in driver.window_handles:
                    driver.switch_to.window(original_window)
            except Exception as close_exc:
                print(f"[vsin] Warning closing isolation tab: {close_exc}", flush=True)
    except Exception as chrome_exc:
        print(f"[vsin] Chrome debugger attachment warning: {chrome_exc}", flush=True)

    # Fallback to test_dk_gz_cookie scraper if direct Chrome attachment did not succeed
    if not fetched_via_chrome:
        fetch_cmd = [
            sys.executable,
            str(repo_dir / "test_dk_gz_cookie.py"),
            "https://data.vsin.com/propicks/active/?",
            picks_filename,
        ]
        try:
            subprocess.run(fetch_cmd, cwd=repo_dir, timeout=120, check=False)
        except Exception as exc:
            print(f"[vsin] Fetch scraper warning: {exc}")

        # Copy html to todays_splits/vsin.picks.html
        html_src = repo_dir / f"{picks_filename}.html"
        gz_src = repo_dir / f"{picks_filename}.html.gz"
        html_dest = repo_dir / "todays_splits" / "vsin.picks.html"
        gz_dest = repo_dir / "todays_splits" / "vsin.picks.html.gz"

        raw_html = None
        if gz_src.exists():
            try:
                import gzip
                with gzip.open(gz_src, "rb") as f_in:
                    raw_html = f_in.read()
            except Exception as exc:
                print(f"[vsin] GZ read warning: {exc}")
        elif html_src.exists():
            try:
                raw_html = html_src.read_bytes()
            except Exception as exc:
                print(f"[vsin] HTML read warning: {exc}")

        if raw_html:
            has_tables = b"<table" in raw_html.lower() or b"vsinexpertid=" in raw_html.lower()
            if has_tables:
                html_dest.write_bytes(raw_html)
                if gz_src.exists():
                    gz_dest.write_bytes(gz_src.read_bytes())
                print(f"[vsin] Copied valid HTML to todays_splits ({len(raw_html)} bytes)")
            else:
                print("[vsin] Warning: Scraped HTML has no pick tables. Preserving existing todays_splits HTML.")

    # 3. Convert HTML to markdown via mdconvert.py
    md_cmd = [sys.executable, str(repo_dir / "mdconvert.py")]
    try:
        subprocess.run(md_cmd, cwd=repo_dir, timeout=120, check=False)
    except Exception as exc:
        print(f"[vsin] mdconvert warning: {exc}")

    # 4. Load parsed markdown picks
    markdown_rows, _, _ = load_vsin_markdown_stream(limit=500)

    # 5. Connect to DB and update/insert picks into temp.picks with Slack integration
    updated_count = 0
    new_count = 0
    slack_client = get_vsin_slack_client() if post_to_slack else None

    try:
        db_dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
        conn = psycopg2.connect(db_dsn)
        conn.autocommit = True
        c = conn.cursor()

        # Ensure temp.picks columns exist and sport is text type
        for col_stmt in (
            "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS vsingameid text",
            "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS expert_name text",
            "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pick_text text",
            "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS sport text",
            "ALTER TABLE temp.picks ALTER COLUMN sport TYPE text",
            "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prop boolean",
            "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS result boolean",
            "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS slack_message_id double precision",
            "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS created_at timestamp with time zone DEFAULT now()",
        ):
            try:
                c.execute(col_stmt)
            except Exception:
                pass

        for row in markdown_rows:
            mid = row.get("mid")
            if not mid:
                continue
            gameid = row.get("vsingameid", "")
            expert = row.get("expert_name", "Unknown Expert")
            pick_text = row.get("pick_text", "")
            sport = row.get("sport", "")
            is_prop = row.get("is_prop", False)
            result_label = row.get("result_label", "")

            outcome = None
            if result_label == "WIN":
                outcome = True
            elif result_label == "LOSS":
                outcome = False

            c.execute("SELECT mid, result, slack_message_id, prop FROM temp.picks WHERE mid = %s", (mid,))
            db_row = c.fetchone()

            # Secondary lookup: if canonical mid was not found, check if pick already exists by (expert, clean_text)
            if not db_row:
                clean_pick = re.sub(r'\[(.*?)\]\(/propicks/game/\?[^)]+\)', r'\1', pick_text or "")
                clean_pick = re.sub(r'\(/propicks/game/\?[^)]+\)', '', clean_pick).strip()
                c.execute(
                    """
                    SELECT mid, result, slack_message_id, prop, vsingameid
                    FROM temp.picks
                    WHERE LOWER(TRIM(expert_name)) = LOWER(TRIM(%s))
                      AND (
                          LOWER(TRIM(pick_text)) = LOWER(TRIM(%s))
                          OR LOWER(REGEXP_REPLACE(pick_text, '\\[(.*?)\\]\\(/propicks/game/\\?[^)]+\\)', '\\1', 'g')) = LOWER(%s)
                      )
                    ORDER BY (slack_message_id IS NOT NULL) DESC, created_at DESC
                    LIMIT 1
                    """,
                    (expert, pick_text, clean_pick.lower()),
                )
                alt_row = c.fetchone()
                if alt_row:
                    alt_mid, alt_result, alt_slack_id, alt_prop, alt_vsingameid = alt_row
                    print(f"[vsin] Found existing pick with alt mid={alt_mid} -> migrating to canonical mid={mid} (vsingameid={gameid})")
                    c.execute(
                        """
                        UPDATE temp.picks
                        SET mid = %s,
                            vsingameid = COALESCE(NULLIF(vsingameid, ''), %s),
                            sport = COALESCE(sport, %s)
                        WHERE mid = %s
                        """,
                        (mid, gameid, sport, alt_mid),
                    )
                    db_row = (mid, alt_result, alt_slack_id, alt_prop)

            if not db_row:
                slack_ts = None
                if post_to_slack and slack_client:
                    try:
                        warning_text = ""
                        g_dt = row.get("game_datetime") or parse_match_datetime(row.get("event_date"), row.get("event_time"))
                        if g_dt and g_dt.time() != datetime.min.time():
                            if g_dt <= datetime.now() + timedelta(minutes=30):
                                warning_text = " *Starting within 30 min! or less!*"
                        clean_pick_text = strip_markdown_links(pick_text)
                        msg = f"{expert} -- {clean_pick_text}{warning_text}"
                        msg = add_pick_bold_encoding(msg)
                        slack_resp = slack_client.chat_postMessage(channel="C0AKB9QPHJ8", text=msg)
                        if slack_resp and slack_resp.get("ts"):
                            slack_ts = float(slack_resp["ts"])
                            print(f"[vsin] Posted pick to #ai-service-plays: ts={slack_ts}")
                    except Exception as slack_err:
                        print(f"[vsin] Error posting pick to Slack: {slack_err}")

                clean_pick_text = strip_markdown_links(pick_text)
                c.execute(
                    """
                    INSERT INTO temp.picks (mid, vsingameid, expert_name, pick_text, sport, prop, result, slack_message_id, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
                    """,
                    (mid, gameid, expert, clean_pick_text, sport, is_prop, outcome, slack_ts),
                )
                new_count += 1
            else:
                prev_result = db_row[1]
                prev_slack_id = db_row[2] if len(db_row) > 2 else None
                prev_prop = db_row[3] if len(db_row) > 3 else is_prop
                is_prop_row = prev_prop if prev_prop is not None else is_prop

                # If pick exists in DB without a Slack post ID, and game hasn't started yet, post it now
                if post_to_slack and slack_client and not prev_slack_id:
                    g_dt = row.get("game_datetime") or parse_match_datetime(row.get("event_date"), row.get("event_time"))
                    from zoneinfo import ZoneInfo
                    now_edt = datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
                    if not g_dt or g_dt >= now_edt - timedelta(minutes=15):
                        try:
                            warning_text = ""
                            if g_dt and g_dt.time() != datetime.min.time():
                                if g_dt <= now_edt + timedelta(minutes=30):
                                    warning_text = " *Starting within 30 min! or less!*"
                            clean_pick_text = strip_markdown_links(pick_text)
                            if clean_pick_text.startswith("[") and not clean_pick_text.endswith("]"):
                                clean_pick_text = clean_pick_text.lstrip("[")
                            msg = f"{expert} -- {clean_pick_text}{warning_text}"
                            msg = add_pick_bold_encoding(msg)
                            slack_resp = slack_client.chat_postMessage(channel="C0AKB9QPHJ8", text=msg)
                            if slack_resp and slack_resp.get("ts"):
                                prev_slack_id = float(slack_resp["ts"])
                                c.execute("UPDATE temp.picks SET slack_message_id = %s WHERE mid = %s", (prev_slack_id, mid))
                                print(f"[vsin] Backfilled unposted pick to #ai-service-plays: mid={mid} ts={prev_slack_id}")
                        except Exception as slack_err:
                            print(f"[vsin] Error backfilling pick to Slack: {slack_err}")

                # For props: track win/loss outcomes from VSiN website updates
                if is_prop_row and outcome is not None and prev_result is None:
                    c.execute("UPDATE temp.picks SET result = %s WHERE mid = %s", (outcome, mid))
                    print(f"[vsin] Updated prop mid={mid} result={outcome} from VSiN website")
                    if post_to_slack and slack_client and prev_slack_id:
                        try:
                            emoji = "white_check_mark" if outcome else "x"
                            str_ts = f"{float(prev_slack_id):.6f}"
                            slack_client.reactions_add(channel="C0AKB9QPHJ8", name=emoji, timestamp=str_ts)
                            print(f"[vsin] Added reaction :{emoji}: to Slack ts={str_ts} for prop mid={mid}")
                        except Exception as r_err:
                            print(f"[vsin] Error adding Slack reaction for prop mid={mid}: {r_err}")
                else:
                    c.execute(
                        "UPDATE temp.picks SET sport = COALESCE(%s, sport) WHERE mid = %s",
                        (sport, mid),
                    )
                updated_count += 1

        deduplicate_temp_picks(c)
        conn.close()

        # Automatically link any new/unlinked VSiN picks to games in sports.data
        try:
            if str(repo_dir) not in sys.path:
                sys.path.insert(0, str(repo_dir))
            from backfill_vsin_game_links import match_picks
            match_picks(use_llm=True, days=1)
        except Exception as link_exc:
            print(f"[vsin] Game link backfill warning: {link_exc}")

        # Monitor SICScore CFB/NFL official plays (DrChao)
        try:
            if str(repo_dir) not in sys.path:
                sys.path.insert(0, str(repo_dir))
            from sicscore_picks import run_sicscore_picks_monitor
            sic_channel = os.getenv("SICSCORE_SLACK_CHANNEL", "sicsports")
            print(f"[vsin] Running SICScore official plays monitor (channel: #{sic_channel})...", flush=True)
            run_sicscore_picks_monitor(channel=sic_channel, dry_run=False)
        except Exception as sic_exc:
            print(f"[vsin] SICScore picks monitor warning: {sic_exc}", flush=True)
    except Exception as db_exc:
        print(f"[vsin] Database sync error: {db_exc}")

    update_last_refreshed_info()
    return {"new_count": new_count, "updated_count": updated_count, "total_markdown": len(markdown_rows)}


def refresh_vsin_picks_no_slack(force=False):
    """Backward-compatible wrapper that refreshes VSiN picks without posting to Slack."""
    return refresh_vsin_picks_with_slack(post_to_slack=False, force=force)


CORRUPTED_VSIN_ROW_RE = re.compile(
    r"^(?P<sport>[A-Z0-9\s/]+?)\s+"
    r"(?:#\d+\s*)?"
    r"(?P<who>.+?)\s*[-\u2013\u2014]?\s*"
    r"(?P<posted>[A-Z][a-z]{2}\s+\d{1,2},\s+\d{1,2}:\d{2}\s+[AP]M|\d{4}-\d{2}-\d{2}\s+@\s+\d{1,2}:\d{2}\s+[AP]M)\s+"
    r"(?:(?P<book>DK|FD|MGM|BETMGM|CIRCA|CZR|CAESARS|ESPN|B365|FAN|FANDUEL|DRAFTKINGS|BR|PN|HR|BOL)\s+)?"
    r"(?P<edate>(?:[A-Z][a-z]{2}\s+[A-Z][a-z]+\s+\d{1,2}(?:st|nd|rd|th)?,\s+\d{4}|Today,\s+[A-Z][a-z]{2}\s+\d{1,2}|[A-Z][a-z]{2},\s+[A-Z][a-z]{2}\s+\d{1,2}|\d{4}-\d{2}-\d{2}))"
    r"(?:\s*[-\u2013\u2014]?\s*(?P<etime>\d{1,2}:\d{2}\s+[AP]M\s+ET))?"
    r"(?:\s*[-\u2013\u2014]?\s*(?:Final|Live|In Progress|Postponed|Delayed))?"
    r"(?:\s*[-\u2013\u2014])?\s+"
    r"(?P<rest>.+)$"
)

KNOWN_VSIN_SHOWS = [
    "VSiN Live",
    "VSiN By The Books",
    "VSiN By the Books",
    "VSiN PrimeTime",
    "VSiN.com",
    "Cashing Out",
    "Cashing In",
    "Follow The Money",
    "Follow the Money",
    "A Numbers Game",
    "Guest",
    "Make It Rain",
    "Prop Points",
    "PrimeLines",
    "Long Shots",
    "Weekend Morning Line",
    "The Greg Peterson Experience",
    "The Handle",
    "Money Moves",
    "Pro Football Blitz",
    "College Football Tailgate",
    "College Lines",
    "Hardwood Handicappers",
    "Betting Across America",
    "Sharp Money",
]


def clean_corrupted_pick_string(s):
    """
    Parses a corrupted single-row string produced when the old 2-row VSiN parser
    consumed the new 1-row tr.pp-row format, extracting clean sport, expert,
    event_date, event_time, pick_text (stripping duplicate matchup prefixes and
    trailing .pp-tag labels), and is_prop.
    """
    if not s:
        return None
    m = CORRUPTED_VSIN_ROW_RE.match(s.strip())
    if not m:
        return None
    sport = m.group("sport").strip()
    who = m.group("who").strip()
    if "–" in who:
        expert = who.split("–", 1)[0].strip()
    else:
        expert = who
        for sh in sorted(KNOWN_VSIN_SHOWS, key=len, reverse=True):
            if who.lower().endswith(" " + sh.lower()):
                expert = who[: -(len(sh) + 1)].strip()
                break
    rest = m.group("rest").strip()
    m_tag = PP_TAG_SUFFIX_RE.search(rest)
    is_prop_tag = False
    if m_tag:
        tag_val = m_tag.group(0).strip().upper()
        if tag_val == "PP":
            is_prop_tag = True
        rest = rest[: m_tag.start()].strip()

    # Strip duplicated matchup prefix ("Away at Home ")
    for m_at in re.finditer(r"\s+at\s+", rest):
        away = rest[: m_at.start()].strip()
        if not away or "(" in away or "[" in away or len(away) > 35:
            continue
        after_at = rest[m_at.end() :]
        tokens = after_at.split()
        stripped = False
        for k in range(1, min(6, len(tokens))):
            home = " ".join(tokens[:k])
            if "(" in home or "[" in home:
                break
            rem = " ".join(tokens[k:])
            if (
                rem.startswith(f"{away} at {home}")
                or rem.startswith(f"{away} (")
                or rem.startswith(f"{home} (")
                or rem.startswith(f"{away} -")
                or rem.startswith(f"{home} -")
                or rem.startswith(f"{away} +")
                or rem.startswith(f"{home} +")
                or rem.startswith(f"{away} ML")
                or rem.startswith(f"{home} ML")
                or re.match(r"^[A-Za-z.\'\-\s]+\((?:OVER|UNDER|[A-Z]{2,4})\)", rem)
                or re.match(r"^(?:Over|Under)\s+\d", rem, re.I)
            ):
                rest = rem
                stripped = True
                break
        if stripped:
            break

    is_prop = is_prop_pick(rest, is_prop_flag=is_prop_tag)
    return {
        "sport": sport,
        "expert": expert,
        "event_date": m.group("edate"),
        "event_time": m.group("etime") or "",
        "pick_text": rest,
        "is_prop": is_prop,
    }


def repair_corrupted_temp_picks(cursor):
    """
    Repairs rows in temp.picks that were saved with the old 2-row parser after VSiN
    switched to a 1-row layout (where sport held the score/result, expert_name held
    Pick N's entire row string, and pick_text held Pick N+1's entire row string).
    """
    try:
        cursor.execute(
            """
            SELECT mid, vsingameid, sport, expert_name, pick_text, prop
            FROM temp.picks
            WHERE LENGTH(expert_name) > 40
               OR sport LIKE '%%–%%'
               OR sport LIKE '%%WIN%%'
               OR sport LIKE '%%LOSS%%'
               OR pick_text ~ '\\d{4}-\\d{2}-\\d{2}\\s+\\d{1,2}:\\d{2}\\s+[AP]M\\s+ET'
            """
        )
        bad_rows = cursor.fetchall()
        if not bad_rows:
            return 0
        repaired = 0
        for mid, vsingameid, sport, expert_name, pick_text, prop in bad_rows:
            parsed_pick = clean_corrupted_pick_string(pick_text)
            parsed_exp = clean_corrupted_pick_string(expert_name)
            parsed = parsed_pick or parsed_exp
            if parsed:
                new_sport = parsed["sport"]
                new_expert = parsed["expert"]
                new_pick = parsed["pick_text"]
                new_prop = bool(prop) or parsed["is_prop"]
                cursor.execute(
                    """
                    UPDATE temp.picks
                    SET sport = %s,
                        expert_name = %s,
                        pick_text = %s,
                        prop = %s
                    WHERE mid = %s
                    """,
                    (new_sport, new_expert, new_pick, new_prop, mid),
                )
                repaired += 1
            elif sport and any(w in sport for w in ("WIN", "LOSS", "–", "-")):
                m_sp = re.search(r"^\d{8}([A-Z]+)", vsingameid or "")
                new_sport = m_sp.group(1) if m_sp else ""
                cursor.execute("UPDATE temp.picks SET sport = %s WHERE mid = %s", (new_sport, mid))
                repaired += 1
        if repaired:
            print(f"[vsin] Repaired {repaired} corrupted VSiN rows in temp.picks.")
        return repaired
    except Exception as exc:
        print(f"[vsin] Error repairing corrupted rows: {exc}")
        return 0


def deduplicate_temp_picks(cursor):
    """
    Purges duplicate pick rows from temp.picks:
    - First repairs any corrupted single-row strings in temp.picks.
    - Clusters rows by (expert_name, clean_pick_text) within 3 days of match/creation date.
    - Always preserves the canonical pick_mid (derived from vsingameid + expert + pick_text).
    - Merges all AI prediction scores, analysis texts, and Slack message IDs into the kept row.
    """
    try:
        from collections import defaultdict
        from datetime import date, timedelta

        repair_corrupted_temp_picks(cursor)

        cursor.execute("""
            SELECT p.mid, p.sports_data_id, p.vsingameid, p.expert_name, p.pick_text, p.created_at,
                   p.average_score, p.score, p.score_openai, p.score_gemini, p.score_claude, p.score_ai,
                   p.prediction_openai_text, p.prediction_gemini_text, p.prediction_claude_text,
                   p.slack_message_id, p.result, p.prop, d.date::date AS match_date,
                   p.score_grok, p.prediction_grok_text, p.score_kimi, p.prediction_kimi_text,
                   p.score_gpt_oss, p.gpt_oss_score, p.prediction_gpt_oss_text, p.gpt_oss_text, p.ai_summary
            FROM temp.picks p
            LEFT JOIN sports.data d ON p.sports_data_id = d.id
            WHERE p.pick_text IS NOT NULL AND p.pick_text != ''
            ORDER BY p.created_at ASC;
        """)
        rows = cursor.fetchall()

        def parse_row_date(r):
            vs_clean = (r[2] or "").strip()
            if vs_clean:
                m_dt = re.search(r'^(\d{4})(\d{2})(\d{2})', vs_clean)
                if m_dt:
                    return date(int(m_dt.group(1)), int(m_dt.group(2)), int(m_dt.group(3)))
            if r[18]:  # sd_match_date
                return r[18]
            if r[5]:   # created_at
                return r[5].date()
            return None

        by_expert_pick = defaultdict(list)
        for row in rows:
            expert = row[3]
            raw_text = row[4]
            clean_txt = re.sub(r'\[(.*?)\]\(/propicks/game/\?[^)]+\)', r'\1', raw_text or "")
            clean_txt = re.sub(r'\(/propicks/game/\?[^)]+\)', '', clean_txt).strip().lower()
            exp_clean = (expert or "").strip().lower()
            by_expert_pick[(exp_clean, clean_txt)].append(row)

        clusters = []
        for (exp_clean, clean_txt), group in by_expert_pick.items():
            if len(group) == 1:
                continue
            visited = set()
            for i in range(len(group)):
                if i in visited:
                    continue
                cluster = [group[i]]
                visited.add(i)
                d_i = parse_row_date(group[i])
                vs_i = (group[i][2] or "").strip()
                for j in range(i + 1, len(group)):
                    if j in visited:
                        continue
                    d_j = parse_row_date(group[j])
                    vs_j = (group[j][2] or "").strip()
                    # Do not merge if both have different non-empty vsingameid (different games in a series)
                    if vs_i and vs_j and vs_i != vs_j:
                        continue
                    # Merge if dates are within 3 days (or either date is unknown)
                    if (d_i and d_j and abs((d_i - d_j).days) <= 3) or not d_i or not d_j:
                        cluster.append(group[j])
                        visited.add(j)
                if len(cluster) > 1:
                    clusters.append(cluster)

        col_names = [
            "mid", "sports_data_id", "vsingameid", "expert_name", "pick_text", "created_at",
            "average_score", "score", "score_openai", "score_gemini", "score_claude", "score_ai",
            "prediction_openai_text", "prediction_gemini_text", "prediction_claude_text",
            "slack_message_id", "result", "prop", "match_date",
            "score_grok", "prediction_grok_text", "score_kimi", "prediction_kimi_text",
            "score_gpt_oss", "gpt_oss_score", "prediction_gpt_oss_text", "gpt_oss_text", "ai_summary"
        ]

        mids_to_delete = []
        merged_count = 0
        for group in clusters:
            # Rank rows:
            # 1. Canonical mid (derived from vsingameid)
            # 2. Has vsingameid
            # 3. Number of populated AI fields
            # 4. Has result
            # 5. Has sports_data_id
            def score_row(r):
                vs_id = (r[2] or "").strip()
                canon_mid = pick_mid(vs_id, r[3], r[4]) if vs_id else None
                is_canonical = 1 if (canon_mid and r[0] == canon_mid) else 0
                has_vs = 1 if vs_id else 0
                ai_field_count = sum(1 for val in list(r[6:15]) + list(r[19:28]) if val is not None)
                has_result = 1 if r[16] is not None else 0
                has_sd = 1 if r[1] is not None else 0
                return (-is_canonical, -has_vs, -ai_field_count, -has_result, -has_sd, r[0])

            group.sort(key=score_row)
            best_row = list(group[0])
            best_mid = best_row[0]

            fields_to_update = {}
            for dup in group[1:]:
                mids_to_delete.append(dup[0])
                for idx in range(len(col_names)):
                    col_name = col_names[idx]
                    if col_name in ("mid", "expert_name", "pick_text", "created_at", "match_date"):
                        continue
                    if best_row[idx] is None and dup[idx] is not None:
                        best_row[idx] = dup[idx]
                        fields_to_update[col_name] = dup[idx]

            # If best_row was missing vsingameid and a duplicate had it, update vsingameid
            for dup in group[1:]:
                dup_vs = (dup[2] or "").strip()
                if dup_vs and not (best_row[2] or "").strip():
                    best_row[2] = dup_vs
                    fields_to_update["vsingameid"] = dup_vs

            if fields_to_update:
                set_clauses = [f"{col} = %s" for col in fields_to_update.keys()]
                params = list(fields_to_update.values()) + [best_mid]
                cursor.execute(f"UPDATE temp.picks SET {', '.join(set_clauses)} WHERE mid = %s;", params)
                merged_count += 1

        if mids_to_delete:
            cursor.execute("DELETE FROM temp.picks WHERE mid IN %s;", [tuple(mids_to_delete)])
            print(f"[vsin] Cleaned out {cursor.rowcount} duplicate rows from temp.picks based on match date (merged AI predictions on {merged_count} rows).")

        # Re-align any remaining rows whose mid is non-canonical after repair
        cursor.execute("SELECT mid FROM temp.picks WHERE mid IS NOT NULL")
        existing_mids = {r[0] for r in cursor.fetchall()}
        cursor.execute("SELECT mid, vsingameid, expert_name, pick_text FROM temp.picks WHERE pick_text IS NOT NULL AND pick_text != ''")
        all_rows = cursor.fetchall()
        for row_mid, vs_id, exp_name, p_text in all_rows:
            if (vs_id or "").startswith(("JD_", "SIC_", "CHAO_")):
                continue
            canon = pick_mid(vs_id or "", exp_name or "", p_text or "")
            if canon and canon != row_mid and canon not in existing_mids:
                cursor.execute("UPDATE temp.picks SET mid = %s WHERE mid = %s", (canon, row_mid))
                existing_mids.discard(row_mid)
                existing_mids.add(canon)
    except Exception as exc:
        print(f"[vsin] Deduplication error: {exc}")


def analyze_vsin_pick(mid):
    """
    Runs model analysis for a single VSiN pick by mid:
    - Matches to sports.data DB entry for DK ID (including prop bet player team resolution).
    - Generates splits and line movement summary context.
    - If no DB entry exists, instructs model to lean on web search tool and highest reasoning.
    - Runs model and updates score & text in temp.picks table.
    """
    import subprocess
    import sys
    from datetime import datetime
    from .models import VsinPick

    repo_dir = Path(settings.BASE_DIR).resolve().parent

    # Load pick details from DB or markdown
    sd_id_val = None
    db_is_prop = False
    try:
        db_pick = VsinPick.objects.get(mid=mid)
        game_id = db_pick.vsingameid or ""
        pick_text = db_pick.pick_text or ""
        expert_name = db_pick.expert_name or "Unknown Expert"
        sport = db_pick.sport or ""
        sd_id_val = db_pick.sports_data_id
        db_is_prop = bool(db_pick.prop)
    except Exception:
        markdown_rows, _, _ = load_vsin_markdown_stream(limit=500)
        matched_row = next((r for r in markdown_rows if r.get("mid") == mid), None)
        if not matched_row:
            return {"error": f"Pick mid {mid} not found"}
        game_id = matched_row.get("vsingameid", "")
        pick_text = matched_row.get("pick_text", "")
        expert_name = matched_row.get("expert_name", "Unknown Expert")
        sport = matched_row.get("sport", "")
        db_is_prop = bool(matched_row.get("is_prop"))

    is_prop_target = db_is_prop or is_prop_pick(pick_text, db_is_prop)
    today_date = datetime.now().strftime("%Y-%m-%d")

    # Look up modified_at timestamp from sports.data
    modified_at_iso = None
    try:
        import psycopg2
        from splits_helper import find_game_in_db
        db_dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
        conn = psycopg2.connect(db_dsn)
        conn.autocommit = True
        c = conn.cursor()
        game_ctx = find_game_in_db(c, game_id, today_date, sport or "MAJ", pick_text, sports_data_id=sd_id_val)
        if game_ctx and game_ctx.get("id"):
            sd_id_val = sd_id_val or game_ctx["id"]
            c.execute("SELECT modified_at FROM sports.data WHERE id = %s", (game_ctx["id"],))
            db_mod_row = c.fetchone()
            if db_mod_row and db_mod_row[0]:
                modified_at_iso = db_mod_row[0].isoformat()
        conn.close()
    except Exception as mod_err:
        print(f"[vsin] Error checking modified_at: {mod_err}")

    cmd = [
        sys.executable,
        str(repo_dir / "run_pick_pipeline.py"),
        "--pick", pick_text,
        "--expert", expert_name,
        "--game-id", game_id or str(mid),
        "--mid", str(mid),
        "--date", today_date,
        "--max-age", "3600",
        "--skip-slack",
    ]
    if sd_id_val:
        cmd.extend(["--sports-data-id", str(sd_id_val)])
    if sport:
        cmd.extend(["--sport", sport])
    if is_prop_target:
        cmd.extend(["--providers", "openai,claude"])

    try:
        res = subprocess.run(cmd, cwd=repo_dir, timeout=1800, check=False)
        print(f"[vsin] run_pick_pipeline exit code: {res.returncode}")
    except Exception as exc:
        print(f"[vsin] run_pick_pipeline error: {exc}")

    # Re-fetch modified_at after pipeline run in case splits were refreshed
    try:
        import psycopg2
        from splits_helper import find_game_in_db
        db_dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
        conn = psycopg2.connect(db_dsn)
        conn.autocommit = True
        c = conn.cursor()
        game_ctx = find_game_in_db(c, game_id, today_date, sport or "MAJ", pick_text)
        if game_ctx and game_ctx.get("id"):
            c.execute("SELECT modified_at FROM sports.data WHERE id = %s", (game_ctx["id"],))
            db_mod_row = c.fetchone()
            if db_mod_row and db_mod_row[0]:
                modified_at_iso = db_mod_row[0].isoformat()
        conn.close()
    except Exception:
        pass

    db_rows = list(VsinPick.objects.filter(mid=mid))
    if db_rows:
        row = build_row({}, db_rows[0])
        row["modified_at"] = modified_at_iso
        return {"success": True, "pick": row, "modified_at": modified_at_iso}
    return {"success": True, "modified_at": modified_at_iso}

