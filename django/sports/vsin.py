#!/usr/bin/env python3
import hashlib
import os
import re
from pathlib import Path

from django.conf import settings

LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
GAME_ID_RE = re.compile(r"gameid=([A-Za-z0-9]+)")
EVENT_DATE_RE = re.compile(r"eventdate=(\d{4}-\d{2}-\d{2})")
EVENT_TIME_RE = re.compile(r"\b(\d{1,2}:\d{2}\s+[AP]M\s+ET)\b", re.IGNORECASE)
POSTED_AT_RE = re.compile(r"(\d{4}-\d{2}-\d{2}\s+@\s+.+)$")


def normalize_spaces(value):
    return re.sub(r"\s+", " ", str(value or "").replace("\xa0", " ")).strip()


def strip_markdown_links(value):
    return normalize_spaces(LINK_RE.sub(lambda match: match.group(1), value or ""))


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
    if "---" in result_cell:
        result_label = result_cell.split("---", 1)[1].strip().upper()
    event_cell_raw = pick_cells[1] if len(pick_cells) > 1 else ""
    event_cell = strip_markdown_links(event_cell_raw)
    vsingameid_match = GAME_ID_RE.search(event_cell_raw)
    event_date_match = EVENT_DATE_RE.search(event_cell_raw)
    event_time_match = EVENT_TIME_RE.search(event_cell)
    pick_text = event_cell.split("---", 1)[-1].strip() if "---" in event_cell else event_cell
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
        "event_date": event_date_match.group(1) if event_date_match else "",
        "event_time": event_time_match.group(1).upper() if event_time_match else "",
        "vsingameid": vsingameid,
        "pick_text": pick_text,
        "db_backed": False,
        "source": "Markdown",
    }


def parse_vsin_picks_markdown(content, limit=500):
    rows = []
    lines = [line for line in content.splitlines() if line.strip().startswith("|")]
    index = 0
    while index < len(lines) - 1:
        meta_cells = markdown_cells(lines[index])
        pick_cells = markdown_cells(lines[index + 1])
        is_meta = len(meta_cells) >= 2 and "vsinexpertid=" in (meta_cells[1] or "")
        is_pick = len(pick_cells) >= 2 and ("gameid=" in pick_cells[1] or "---" in pick_cells[1])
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
    paths = list(candidate_vsin_pick_paths())
    for path in paths:
        if path.exists():
            try:
                return parse_vsin_picks_markdown(path.read_text(encoding="utf-8"), limit), str(path), ""
            except OSError as exc:
                return [], str(path), f"Unable to read VSiN pick stream: {exc}"
    return [], "", "No vsin.picks.md file found in todays_splits."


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
    for label, score_attr, text_attr in (
        ("OpenAI", "score_openai", "prediction_openai_text"),
        ("Gemini", "score_gemini", "prediction_gemini_text"),
        ("Claude", "score_claude", "prediction_claude_text"),
    ):
        score = getattr(db_pick, score_attr, None) if db_pick else None
        text = getattr(db_pick, text_attr, "") if db_pick else ""
        providers.append(
            {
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


def build_row(markdown_row, db_pick=None):
    db_result = result_from_db(getattr(db_pick, "result", None)) if db_pick else ""
    result_label_value = markdown_row.get("result_label") or db_result
    row = {
        **markdown_row,
        "db_backed": db_pick is not None,
        "source": "DB + Markdown" if db_pick and markdown_row else ("DB" if db_pick else "Markdown"),
        "providers": provider_rows(db_pick),
        "average_score": getattr(db_pick, "average_score", None) if db_pick else None,
    }
    if db_pick:
        row["mid"] = getattr(db_pick, "mid", None) or row.get("mid")
        row["vsingameid"] = getattr(db_pick, "vsingameid", None) or row.get("vsingameid", "")
        row["sport"] = (getattr(db_pick, "sport", None) or row.get("sport", "") or "").upper()
        row["expert_name"] = getattr(db_pick, "expert_name", None) or row.get("expert_name", "")
        row["pick_text"] = getattr(db_pick, "pick_text", None) or row.get("pick_text", "")
    row["result_label"] = result_label_value
    row["result_class"] = result_class(result_label_value)
    row["average_score_label"] = score_label(row.get("average_score"))
    return row


def merge_vsin_picks(markdown_rows, db_rows):
    db_by_mid = {pick.mid: pick for pick in db_rows if getattr(pick, "mid", None) is not None}
    rows = []
    seen = set()

    for markdown_row in markdown_rows:
        mid = markdown_row.get("mid")
        db_pick = db_by_mid.get(mid)
        if mid is not None:
            seen.add(mid)
        rows.append(build_row(markdown_row, db_pick))

    for db_pick in db_rows:
        if db_pick.mid in seen:
            continue
        rows.append(build_row({}, db_pick))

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
    for row in rows:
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
    return {
        "pick_count": len(rows),
        "db_backed_count": sum(1 for row in rows if row["db_backed"]),
        "analyzed_count": analyzed_count,
        "pending_count": max(0, len(rows) - analyzed_count),
        "avg_score_label": score_label(avg_score),
        "source_label": "File" if source_path else "DB",
    }
