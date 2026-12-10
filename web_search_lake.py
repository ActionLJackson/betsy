#!/usr/bin/env python3
"""
web_search_lake.py
==================
Captures, indexes, and freezes verbatim web_search tool results from Betsy's
Antigravity CLI (`agy`) runs into:
  1. Portable daily JSONL files: `data_lake/web_search/web_search_YYYY-MM-DD.jsonl`
     (DuckDB-ready, matching `data_lake/covers/` and `data_lake/action_network/`).
  2. PostgreSQL table: `sports.web_search_snapshots`
     (indexed by `conversation_id`, `sports_data_id`, `snapshot_id`, `attempt_id`,
     `mid`, `sport`, `pre_kickoff`, `captured_date`).

Designed for zero-lookahead historical backtesting and cross-model replay:
  - Extracts every `search_web` (and `read_url_content`) query + verbatim summary
    and source list from `~/.gemini/antigravity-cli/brain/<cid>/.system_generated/logs/transcript_full.jsonl`.
  - Links each run to `sports.data`, `public.sports_gameanalysissnapshot`,
    `public.sports_modelanalysisattempt`, and `temp.picks`.
  - Computes `pre_kickoff` and `minutes_to_kickoff` (respecting Betsy's 12:00 AM
    `00:00:00` unconfirmed start-time rule).
  - Builds a clean `frozen_search_markdown` dossier (queries, timestamps, verbatim
    search results, sources — zero betting splits, zero AI verdicts) so any model
    (OpenAI, new Gemini/Claude, local weights) can be backtested under identical
    pre-kickoff search conditions with live web search disabled.

CLI Usage:
  python3 web_search_lake.py --sync                        # Incremental local sync
  python3 web_search_lake.py --sync --ssh-host betsy       # Pull unseen history from Lightsail `betsy`
  python3 web_search_lake.py --conversation-id <UUID> ...  # Immediate single-run capture
  python3 web_search_lake.py --export-replay --sports-data-id 2530185
  python3 web_search_lake.py --stats
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import fcntl
import glob
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

try:
    import psycopg2
    from psycopg2.extras import Json
except ImportError:
    psycopg2 = None  # type: ignore[assignment]
    Json = None  # type: ignore[assignment]


REPO_DIR = Path(__file__).resolve().parent
LAKE_DIR = REPO_DIR / "data_lake" / "web_search"
DEFAULT_BRAIN_ROOT = Path.home() / ".gemini" / "antigravity-cli" / "brain"
NY_TZ = ZoneInfo("America/New_York")
UTC_TZ = dt.timezone.utc

DEFAULT_DB_DSN = (
    os.environ.get("SPORTS_DB_DSN")
    or f"dbname='sports' user='postgres' host='{os.environ.get('PGHOST', 'localhost')}' port='{os.environ.get('PGPORT', '5432')}'"
)


def is_web_search_snapshots_paused() -> bool:
    """
    Paused by default (`WEB_SEARCH_SNAPSHOTS_PAUSED=1`) so background transcript
    scanning and DB snapshot ingestion add zero CPU, disk I/O, or replication load.
    Set `WEB_SEARCH_SNAPSHOTS_PAUSED=0` in the environment to resume capturing.
    """
    val = os.environ.get("WEB_SEARCH_SNAPSHOTS_PAUSED", "1").strip().lower()
    return val not in ("0", "false", "no", "off")

BETSY_PROMPT_MARKERS = (
    "Target Selection:",
    "Target Pick Under Evaluation:",
    "Fundamental & Blinded-KNN",
    "CRITICAL ANTI-BIAS",
    "CRITICAL SPLITS-FREE HANDICAPPING",
    "MAD_GOOD_BET",
    "VERY_BAD_BET",
    "Prediction Score:",
    "splits-free fundamental",
    "Betting Splits",
    "Game ID:",
    "sports_data_id",
)

NON_BETSY_EXCLUSIONS = (
    "Search the web for the real ",
    "Use search_web to check who won the 2025 Super Bowl",
)

SOURCE_LINE_RE = re.compile(r"^\[(\d+)\]\s+\[([^\]]+)\]\(([^)]+)\)\s*$")
SEARCH_SUMMARY_HEADER_RE = re.compile(
    r'The search for "(.*?)" returned the following summary:\s*\n?',
    re.DOTALL,
)
CREATED_AT_RE = re.compile(r"^Created At:\s*(.+)$", re.MULTILINE)
COMPLETED_AT_RE = re.compile(r"^Completed At:\s*(.+)$", re.MULTILINE)

SCHEMA_DDL = """
CREATE SCHEMA IF NOT EXISTS sports;

CREATE TABLE IF NOT EXISTS sports.web_search_snapshots (
    conversation_id       TEXT PRIMARY KEY,
    captured_at           TIMESTAMPTZ NOT NULL,
    captured_date         DATE NOT NULL,
    source_host           TEXT NOT NULL DEFAULT 'mac_studio',
    sports_data_id        INTEGER,
    snapshot_id           UUID,
    attempt_id            INTEGER,
    mid                   INTEGER,
    sport                 TEXT,
    game_date             TIMESTAMP,
    home_team             TEXT,
    away_team             TEXT,
    selection_text        TEXT,
    is_prop               BOOLEAN NOT NULL DEFAULT FALSE,
    provider              TEXT,
    model                 TEXT,
    pre_kickoff           BOOLEAN,
    minutes_to_kickoff    DOUBLE PRECISION,
    search_count          INTEGER NOT NULL DEFAULT 0,
    queries               JSONB NOT NULL DEFAULT '[]'::jsonb,
    search_results        JSONB NOT NULL DEFAULT '[]'::jsonb,
    frozen_search_markdown TEXT NOT NULL DEFAULT '',
    final_score           DOUBLE PRECISION,
    final_response        TEXT,
    input_tokens          INTEGER,
    output_tokens         INTEGER,
    cache_read_tokens     INTEGER,
    prompt_sha256         TEXT,
    transcript_path       TEXT,
    lake_file             TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ws_snapshots_game_id
    ON sports.web_search_snapshots (sports_data_id);
CREATE INDEX IF NOT EXISTS idx_ws_snapshots_snapshot_id
    ON sports.web_search_snapshots (snapshot_id);
CREATE INDEX IF NOT EXISTS idx_ws_snapshots_attempt_id
    ON sports.web_search_snapshots (attempt_id);
CREATE INDEX IF NOT EXISTS idx_ws_snapshots_mid
    ON sports.web_search_snapshots (mid);
CREATE INDEX IF NOT EXISTS idx_ws_snapshots_captured_date
    ON sports.web_search_snapshots (captured_date DESC);
CREATE INDEX IF NOT EXISTS idx_ws_snapshots_sport_pre
    ON sports.web_search_snapshots (sport, pre_kickoff, captured_at DESC);
"""


def _is_primary_publisher(conn) -> bool:
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'betsy_data_pub')")
            row = cur.fetchone()
            return bool(row and row[0])
    except Exception:
        return False


def get_db_connection(dsn: Optional[str] = None):
    explicit = dsn or os.environ.get("SPORTS_DB_DSN")
    if explicit:
        conn = psycopg2.connect(explicit)
        conn.autocommit = True
        return conn

    conn = psycopg2.connect(DEFAULT_DB_DSN)
    conn.autocommit = True
    # If running on Lightsail replica (no betsy_data_pub on :5432) and Mac Studio tunnel (:15432) is up,
    # route writes directly to Mac Studio's Primary Publisher so all hosts land in one canonical table.
    from venv_python import is_standalone_mode
    if not is_standalone_mode() and not _is_primary_publisher(conn):
        try:
            with socket.create_connection(("127.0.0.1", 15432), timeout=1.0):
                tunnel_dsn = "dbname='sports' user='postgres' host='127.0.0.1' port='15432'"
                t_conn = psycopg2.connect(tunnel_dsn, connect_timeout=4)
                t_conn.autocommit = True
                if _is_primary_publisher(t_conn):
                    conn.close()
                    return t_conn
                t_conn.close()
        except Exception:
            pass
    return conn


def ensure_web_search_table(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(SCHEMA_DDL)


def detect_source_host() -> str:
    env_host = os.environ.get("BETSY_SOURCE_HOST", "").strip()
    if env_host:
        return env_host
    hn = socket.gethostname().lower()
    if "neo" in hn:
        return "neo"
    if "ubuntu" in hn or "ip-" in hn or "lightsail" in hn or "betsy" in hn:
        return "betsy"
    return "mac_studio"


def parse_iso_timestamp(raw: Optional[str]) -> Optional[dt.datetime]:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(s)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC_TZ)
        return parsed.astimezone(UTC_TZ)
    except ValueError:
        return None


def score_from_text(content: Optional[str]) -> Optional[float]:
    """Mirrors `django/sports/analysis.py:score_from_text` for consistent baseline scoring."""
    if not content:
        return None

    # JSON response fallback (gpt-oss-120b-v2)
    m_json = re.search(r'"confidence_score"\s*:\s*(\d+(?:\.\d+)?)', content)
    if m_json:
        try:
            val = float(m_json.group(1))
            if 0.0 <= val <= 10.0:
                return round(val, 1)
        except ValueError:
            pass

    explicit_matches = list(
        re.finditer(
            r"(?:prediction\s*(?:score|value)|confidence\s*score|confidence|score|rating)\s*:\s*(\d+(?:\.\d+)?)\s*(?:/\s*10)?",
            content,
            re.IGNORECASE,
        )
    )
    if explicit_matches:
        for m in reversed(explicit_matches):
            try:
                val = float(m.group(1))
                if 0.0 <= val <= 10.0:
                    return round(val, 1)
            except ValueError:
                continue

    general_matches = list(re.finditer(r"(\d+(?:\.\d+)?)\s*/\s*10", content))
    if general_matches:
        for m in reversed(general_matches):
            try:
                val = float(m.group(1))
                if 0.0 <= val <= 10.0:
                    return round(val, 1)
            except ValueError:
                continue

    pred_matches = list(
        re.finditer(
            r"Prediction:\s*(strong_agree|lean_agree|neutral|lean_disagree|strong_disagree)",
            content,
            re.IGNORECASE,
        )
    )
    if pred_matches:
        p = pred_matches[-1].group(1).lower()
        mapping = {
            "strong_agree": 8.5,
            "lean_agree": 6.5,
            "neutral": 5.0,
            "lean_disagree": 3.5,
            "strong_disagree": 1.5,
        }
        if p in mapping:
            return mapping[p]

    if "MAD_GOOD_BET" in content:
        return 8.0
    if "VERY_BAD_BET" in content:
        return 2.0
    return None


def infer_provider_from_model_and_prompt(model: Optional[str], user_prompt: str) -> str:
    m = (model or "").lower()
    if "claude" in m:
        return "claude"
    if "gpt-oss" in m or "gpt_oss" in m:
        return "gpt_oss"
    if "grok" in m:
        return "grok"
    if "gpt-5" in m or "gpt-6" in m or "o3" in m or "o4" in m:
        return "openai"
    if "CRITICAL SPLITS-FREE HANDICAPPING DIRECTIVE" in user_prompt and "Respond ONLY with a valid JSON object" in user_prompt:
        return "gpt_oss"
    if "gemini" in m:
        return "gemini"
    return "unknown"


def is_betsy_analysis_prompt(user_prompt: str) -> bool:
    if not user_prompt:
        return False
    for excl in NON_BETSY_EXCLUSIONS:
        if excl in user_prompt:
            return False
    return any(marker in user_prompt for marker in BETSY_PROMPT_MARKERS)


def _strip_duplicate_header_timestamps(raw_content: str) -> Tuple[Optional[str], Optional[str], str]:
    created_matches = CREATED_AT_RE.findall(raw_content)
    completed_matches = COMPLETED_AT_RE.findall(raw_content)
    created_at = created_matches[0].strip() if created_matches else None
    completed_at = completed_matches[0].strip() if completed_matches else None

    cleaned_lines: List[str] = []
    for line in raw_content.splitlines():
        if line.startswith("Created At:") or line.startswith("Completed At:"):
            continue
        cleaned_lines.append(line)
    body = "\n".join(cleaned_lines).strip()
    return created_at, completed_at, body


def parse_search_web_output(
    raw_content: str,
    step_index: int,
    tool_name: str,
    tool_args: Dict[str, Any],
    step_created_at: Optional[str] = None,
) -> Dict[str, Any]:
    created_at, completed_at, body = _strip_duplicate_header_timestamps(raw_content)
    query = str(tool_args.get("query") or "").strip()
    domain = str(tool_args.get("domain") or "").strip() or None
    url_arg = str(tool_args.get("Url") or tool_args.get("url") or "").strip() or None

    summary = body
    sources: List[Dict[str, Any]] = []

    if tool_name == "search_web":
        m_hdr = SEARCH_SUMMARY_HEADER_RE.search(body)
        if m_hdr:
            if not query:
                query = m_hdr.group(1).strip()
            body_after_hdr = body[m_hdr.end():].strip()
        else:
            body_after_hdr = body

        # Split off "Sources:" footer
        sources_split = re.split(r"\n+Sources:\s*\n", body_after_hdr, maxsplit=1)
        summary = sources_split[0].strip()
        if len(sources_split) > 1:
            for src_line in sources_split[1].splitlines():
                src_line = src_line.strip()
                m_src = SOURCE_LINE_RE.match(src_line)
                if m_src:
                    sources.append({
                        "index": int(m_src.group(1)),
                        "label": m_src.group(2).strip(),
                        "url": m_src.group(3).strip(),
                    })
    else:
        # read_url_content or similar web fetch tool
        if not query and url_arg:
            query = url_arg

    return {
        "step_index": step_index,
        "tool": tool_name,
        "query": query,
        "domain": domain,
        "url": url_arg,
        "created_at": created_at or step_created_at,
        "completed_at": completed_at,
        "summary": summary,
        "sources": sources,
        "raw_content": body,
    }


def extract_prompt_metadata(user_prompt: str) -> Dict[str, Any]:
    meta: Dict[str, Any] = {
        "sports_data_id": None,
        "snapshot_id": None,
        "attempt_id": None,
        "mid": None,
        "sport": None,
        "game_date_hint": None,
        "away_team_hint": None,
        "home_team_hint": None,
        "selection_text": None,
        "is_prop": False,
    }
    if not user_prompt:
        return meta

    # 1. Exact Django analysis_snapshot_<uuid>_<attempt_id>.md attachment
    m_snap = re.search(r"analysis_snapshot_([0-9a-fA-F-]{36})_(\d+)\.md", user_prompt)
    if m_snap:
        meta["snapshot_id"] = m_snap.group(1).lower()
        meta["attempt_id"] = int(m_snap.group(2))

    # 2. Exact fundamental_knn_<id>.md or game_splits_<id>.md attachment (often temp.picks.mid or sports.data.id)
    m_fknn = re.search(r"(?:fundamental_knn|game_splits)_(\d+)\.md", user_prompt)
    if m_fknn:
        meta["mid_or_game_id_file"] = int(m_fknn.group(1))

    # 2b. Legacy v1 DK ID (e.g. `Date/time: 2026-11-21 19:00:00 | Sport: NHL | DK ID: 20261121NHL00100`)
    m_dkid = re.search(r"DK ID:\s*([A-Za-z0-9_-]+)", user_prompt)
    if m_dkid:
        meta["dk_id_hint"] = m_dkid.group(1).strip()

    # 3. Explicit Game ID from Fundamental & Blinded-KNN header
    m_gid = re.search(r"\*\*Game ID:\*\*\s*(\d+)", user_prompt) or re.search(r"Game ID:\s*(\d+)", user_prompt)
    if m_gid:
        meta["sports_data_id"] = int(m_gid.group(1))
        if meta.get("mid_or_game_id_file") and meta["mid_or_game_id_file"] != meta["sports_data_id"]:
            meta["mid"] = meta["mid_or_game_id_file"]

    # 4. Sport & Date & Matchup header (v2 Fundamental+KNN and legacy v1 game_splits)
    m_sport = re.search(r"\*\*Sport:\*\*\s*([A-Za-z0-9_-]+)", user_prompt) or re.search(
        r"\|\s*Sport:\s*([A-Za-z0-9_-]+)", user_prompt
    )
    if m_sport:
        meta["sport"] = m_sport.group(1).upper().strip()

    m_date = re.search(r"\*\*Date:\*\*\s*([0-9]{4}-[0-9]{2}-[0-9]{2}(?:\s+[0-9]{2}:[0-9]{2}:[0-9]{2})?)", user_prompt) or re.search(
        r"Date/time:\s*([0-9]{4}-[0-9]{2}-[0-9]{2}(?:\s+[0-9]{2}:[0-9]{2}:[0-9]{2})?)", user_prompt
    )
    if m_date:
        meta["game_date_hint"] = m_date.group(1).strip()

    m_matchup = re.search(r"#\s*Fundamental & Blinded-KNN Context:\s*(.+?)\s*@\s*(.+?)\s*$", user_prompt, re.MULTILINE) or re.search(
        r"^##\s+([^\n@]+?)\s*@\s*([^\n@]+?)\s*$", user_prompt, re.MULTILINE
    )
    if m_matchup:
        meta["away_team_hint"] = m_matchup.group(1).strip()
        meta["home_team_hint"] = m_matchup.group(2).strip()

    # 5. Target Pick / Selection
    m_pick = re.search(r"\*\*Target Pick Under Evaluation:\*\*\s*`([^`]+)`", user_prompt)
    if m_pick:
        sel = m_pick.group(1).strip()
    else:
        m_ts = re.search(r"^Target Selection:\s*(.+)$", user_prompt, re.MULTILINE)
        sel = m_ts.group(1).strip() if m_ts else ""
        if not sel:
            m_prop_t = re.search(r"\*\*Parsed Prop Target\*\*:\s*`([^`]+)`", user_prompt)
            if m_prop_t:
                sel = m_prop_t.group(1).strip()
    if sel:
        # Clean GPT-OSS trailing instruction suffix: "... : Evaluate this play strictly using ..."
        sel = re.split(r"\s*:\s*Evaluate this (?:play|sports wager)\b", sel, maxsplit=1)[0].strip()
        meta["selection_text"] = sel[:400]

    # 6. Prop heuristic
    sel_low = (meta["selection_text"] or "").lower()
    if (
        "prop telemetry" in user_prompt.lower()
        or "pikkit player prop" in user_prompt.lower()
        or any(
            k in sel_low
            for k in (
                "points", "rebounds", "assists", "shots on goal", "strikeouts",
                "passing yards", "rushing yards", "receiving yards", "touchdowns",
                "total bases", "hits", "threes", "3-pointers", "anytime scorer",
                "assist ", "shots/", "+ points", "pts+reb", "pra",
            )
        )
    ):
        meta["is_prop"] = True

    return meta


def build_frozen_search_markdown(
    selection_text: Optional[str],
    sport: Optional[str],
    away_team: Optional[str],
    home_team: Optional[str],
    game_date: Optional[Any],
    captured_at: dt.datetime,
    search_results: List[Dict[str, Any]],
) -> str:
    """
    Renders a clean, leak-free frozen web search dossier containing ONLY
    the timestamped search queries, verbatim search summaries, and sources.
    Safe to inject directly into any model for exact-condition backtesting.
    """
    cap_ny = captured_at.astimezone(NY_TZ).strftime("%Y-%m-%d %H:%M:%S %Z")
    matchup = f"{away_team} @ {home_team}" if away_team and home_team else (selection_text or "Matchup")
    lines = [
        f"# Frozen Web Search Context: {matchup}",
        f"**Captured At:** {cap_ny} | **Sport:** {sport or 'N/A'} | **Game Date:** {game_date or 'N/A'} | **Searches:** {len(search_results)}",
    ]
    if selection_text:
        lines.append(f"**Original Target Selection:** `{selection_text}`")
    lines.extend([
        "",
        "> **FROZEN PRE-GAME SEARCH SNAPSHOT:** The search results below were recorded live at the timestamp above. Do NOT use external live web search when replaying this context.",
        "",
    ])
    for idx, sr in enumerate(search_results, 1):
        q = sr.get("query") or "(unspecified query)"
        ts = sr.get("created_at") or ""
        dom = f" (domain: `{sr['domain']}`)" if sr.get("domain") else ""
        lines.append(f"## Search #{idx}: `{q}`{dom}")
        if ts:
            lines.append(f"*Executed: {ts}*")
        lines.append("")
        summary = (sr.get("summary") or sr.get("raw_content") or "").strip()
        if summary:
            lines.append(summary)
        srcs = sr.get("sources") or []
        if srcs:
            lines.append("")
            lines.append("**Sources:**")
            for s in srcs:
                lines.append(f"- [{s.get('index', '')}] {s.get('label', 'source')}: {s.get('url', '')}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def parse_transcript_lines(
    lines: Iterable[str],
    conversation_id: str,
    source_host: str = "mac_studio",
    transcript_path: Optional[str] = None,
    require_betsy_prompt: bool = True,
    require_search_web: bool = True,
) -> Optional[Dict[str, Any]]:
    steps: List[Dict[str, Any]] = []
    for raw_line in lines:
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            steps.append(json.loads(raw_line))
        except Exception:
            continue

    if not steps:
        return None

    user_step = next((s for s in steps if s.get("type") == "USER_INPUT"), steps[0])
    user_prompt = str(user_step.get("content") or "")

    if require_betsy_prompt and not is_betsy_analysis_prompt(user_prompt):
        return None

    captured_at = parse_iso_timestamp(user_step.get("created_at"))
    if captured_at is None:
        captured_at = dt.datetime.now(UTC_TZ)

    # Pair PLANNER_RESPONSE tool_calls 1:1 with subsequent GENERIC tool output steps
    pending_tools: List[Tuple[str, Dict[str, Any]]] = []
    search_results: List[Dict[str, Any]] = []
    model_used: Optional[str] = None
    final_response = ""
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0

    for st in steps:
        stype = st.get("type")
        if stype == "PLANNER_RESPONSE":
            if st.get("model") and not model_used:
                model_used = str(st["model"]).strip()
            input_tokens += int(st.get("input_tokens") or 0)
            output_tokens += int(st.get("output_tokens") or 0)
            cache_read_tokens += int(st.get("cache_read_tokens") or 0)
            tcs = st.get("tool_calls") or []
            if tcs:
                for tc in tcs:
                    pending_tools.append((str(tc.get("name") or ""), tc.get("args") or {}))
            content = str(st.get("content") or "").strip()
            if content:
                final_response = content
        elif stype == "GENERIC":
            raw_content = str(st.get("content") or "")
            tool_name, tool_args = pending_tools.pop(0) if pending_tools else ("", {})
            is_search_like = (
                tool_name in ("search_web", "read_url_content")
                or "returned the following summary:" in raw_content
            )
            if is_search_like:
                eff_tool = tool_name or "search_web"
                parsed_sr = parse_search_web_output(
                    raw_content=raw_content,
                    step_index=int(st.get("step_index") or 0),
                    tool_name=eff_tool,
                    tool_args=tool_args,
                    step_created_at=st.get("created_at"),
                )
                search_results.append(parsed_sr)

    if require_search_web and not search_results:
        return None

    meta = extract_prompt_metadata(user_prompt)
    provider = infer_provider_from_model_and_prompt(model_used, user_prompt)
    captured_ny = captured_at.astimezone(NY_TZ)
    captured_date = captured_ny.date()
    lake_rel = f"data_lake/web_search/web_search_{captured_date.isoformat()}.jsonl"

    queries = [sr["query"] for sr in search_results if sr.get("query")]
    final_score = score_from_text(final_response)
    prompt_sha = hashlib.sha256(user_prompt.encode("utf-8", errors="ignore")).hexdigest()

    rec: Dict[str, Any] = {
        "conversation_id": conversation_id,
        "captured_at": captured_at,
        "captured_date": captured_date,
        "source_host": source_host,
        "sports_data_id": meta.get("sports_data_id"),
        "snapshot_id": meta.get("snapshot_id"),
        "attempt_id": meta.get("attempt_id"),
        "mid": meta.get("mid"),
        "_mid_or_game_id_file": meta.get("mid_or_game_id_file"),
        "_dk_id_hint": meta.get("dk_id_hint"),
        "sport": meta.get("sport"),
        "game_date": None,
        "_game_date_hint": meta.get("game_date_hint"),
        "home_team": meta.get("home_team_hint"),
        "away_team": meta.get("away_team_hint"),
        "selection_text": meta.get("selection_text"),
        "is_prop": bool(meta.get("is_prop")),
        "provider": provider,
        "model": model_used,
        "pre_kickoff": None,
        "minutes_to_kickoff": None,
        "search_count": len(search_results),
        "queries": queries,
        "search_results": search_results,
        "frozen_search_markdown": "",
        "final_score": final_score,
        "final_response": final_response,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "prompt_sha256": prompt_sha,
        "transcript_path": transcript_path,
        "lake_file": lake_rel,
    }
    return rec


def link_record_to_db(cur, rec: Dict[str, Any]) -> Dict[str, Any]:
    """
    Resolves exact `sports_data_id`, `snapshot_id`, `attempt_id`, `mid`,
    `sport`, `game_date`, `home_team`, `away_team`, `pre_kickoff`, and
    `minutes_to_kickoff` against PostgreSQL.
    """
    captured_at: dt.datetime = rec["captured_at"]
    captured_ny_naive = captured_at.astimezone(NY_TZ).replace(tzinfo=None)

    # 1. Resolve via attempt_id if present
    if rec.get("attempt_id"):
        cur.execute(
            """
            SELECT a.id, a.snapshot_id::text, a.provider, s.sports_data_id, s.selection_text
            FROM public.sports_modelanalysisattempt a
            JOIN public.sports_gameanalysissnapshot s ON s.id = a.snapshot_id
            WHERE a.id = %s
            """,
            (rec["attempt_id"],),
        )
        row = cur.fetchone()
        if row:
            rec["attempt_id"] = int(row[0])
            rec["snapshot_id"] = row[1]
            if row[2]:
                rec["provider"] = row[2]
            if row[3] and not rec.get("sports_data_id"):
                rec["sports_data_id"] = int(row[3])
            if row[4] and not rec.get("selection_text"):
                rec["selection_text"] = row[4]

    # 2. Resolve via snapshot_id if present and sports_data_id still missing
    if rec.get("snapshot_id") and not rec.get("sports_data_id"):
        cur.execute(
            "SELECT sports_data_id, selection_text FROM public.sports_gameanalysissnapshot WHERE id = %s::uuid",
            (rec["snapshot_id"],),
        )
        row = cur.fetchone()
        if row:
            rec["sports_data_id"] = int(row[0])
            if row[1] and not rec.get("selection_text"):
                rec["selection_text"] = row[1]

    # 3. Resolve via mid (or fundamental_knn_<id>.md candidate)
    cand_mid = rec.get("mid") or rec.get("_mid_or_game_id_file")
    if cand_mid:
        cur.execute(
            "SELECT mid, sports_data_id, sport, pick_text, prop FROM temp.picks WHERE mid = %s",
            (int(cand_mid),),
        )
        row = cur.fetchone()
        if row:
            rec["mid"] = int(row[0])
            if row[1] and not rec.get("sports_data_id"):
                rec["sports_data_id"] = int(row[1])
            if row[2] and not rec.get("sport"):
                rec["sport"] = str(row[2]).upper()
            if row[3] and not rec.get("selection_text"):
                rec["selection_text"] = row[3]
            if row[4] is True:
                rec["is_prop"] = True

    # 4. Fallback: match by exact selection_text in sports_gameanalysissnapshot (within +/- 6h)
    sel = (rec.get("selection_text") or "").strip()
    if sel and not rec.get("snapshot_id"):
        cur.execute(
            """
            SELECT s.id::text, s.sports_data_id
            FROM public.sports_gameanalysissnapshot s
            WHERE s.selection_text = %s
              AND s.created_at BETWEEN %s - INTERVAL '6 hours' AND %s + INTERVAL '2 hours'
            ORDER BY ABS(EXTRACT(EPOCH FROM (s.created_at - %s))) ASC
            LIMIT 1
            """,
            (sel, captured_at, captured_at, captured_at),
        )
        row = cur.fetchone()
        if row:
            rec["snapshot_id"] = row[0]
            if row[1] and not rec.get("sports_data_id"):
                rec["sports_data_id"] = int(row[1])

    # 5. Fallback: match by pick_text in temp.picks (within +/- 24h)
    if sel and not rec.get("mid"):
        # Clean common suffixes like " (Away @ Home)" or " [JD Context: ...]"
        sel_core = re.split(r"\s*\[(?:JD Context|INJURY|PIKKIT)", sel, maxsplit=1)[0].strip()
        sel_no_paren = re.sub(r"\s*\([^)]+@[^)]+\)\s*$", "", sel_core).strip()
        cur.execute(
            """
            SELECT mid, sports_data_id, sport, prop
            FROM temp.picks
            WHERE (pick_text = %s OR pick_text = %s OR pick_text = %s)
              AND COALESCE(modified_at, created_at) BETWEEN %s - INTERVAL '36 hours' AND %s + INTERVAL '12 hours'
            ORDER BY ABS(EXTRACT(EPOCH FROM (COALESCE(modified_at, created_at) - %s))) ASC
            LIMIT 1
            """,
            (sel, sel_core, sel_no_paren, captured_at, captured_at, captured_at),
        )
        row = cur.fetchone()
        if row:
            rec["mid"] = int(row[0])
            if row[1] and not rec.get("sports_data_id"):
                rec["sports_data_id"] = int(row[1])
            if row[2] and not rec.get("sport"):
                rec["sport"] = str(row[2]).upper()
            if row[3] is True:
                rec["is_prop"] = True

    # 3b. Resolve via dk_id_hint from legacy v1 splits headers
    if not rec.get("sports_data_id") and rec.get("_dk_id_hint"):
        cur.execute(
            "SELECT id FROM sports.data WHERE dk_id = %s ORDER BY id DESC LIMIT 1",
            (rec["_dk_id_hint"],),
        )
        row = cur.fetchone()
        if row:
            rec["sports_data_id"] = int(row[0])

    # 6. Fallback: extract `(Away @ Home)` from selection_text or prompt header hints and match sports.data within +/- 48h
    if not rec.get("sports_data_id"):
        away_q = rec.get("away_team")
        home_q = rec.get("home_team")
        if (not away_q or not home_q) and sel:
            m_at = re.search(r"\(([^()@]+?)\s*@\s*([^()@]+?)\)", sel) or re.match(
                r"^([^@-]+?)\s*@\s*([^@-]+?)\s*-", sel
            )
            if m_at:
                away_q, home_q = m_at.group(1).strip(), m_at.group(2).strip()
        if away_q and home_q:
            cur.execute(
                """
                SELECT id
                FROM sports.data
                WHERE LOWER(away_team) = LOWER(%s)
                  AND LOWER(home_team) = LOWER(%s)
                  AND date BETWEEN %s - INTERVAL '48 hours' AND %s + INTERVAL '72 hours'
                ORDER BY ABS(EXTRACT(EPOCH FROM (date - %s))) ASC
                LIMIT 1
                """,
                (away_q, home_q, captured_ny_naive, captured_ny_naive, captured_ny_naive),
            )
            row = cur.fetchone()
            if row:
                rec["sports_data_id"] = int(row[0])

    # 7. If we have snapshot_id + provider but no attempt_id, match the nearest ModelAnalysisAttempt
    if rec.get("snapshot_id") and not rec.get("attempt_id") and rec.get("provider"):
        cur.execute(
            """
            SELECT id
            FROM public.sports_modelanalysisattempt
            WHERE snapshot_id = %s::uuid
              AND provider = %s
              AND COALESCE(started_at, created_at) BETWEEN %s - INTERVAL '15 minutes' AND %s + INTERVAL '15 minutes'
            ORDER BY ABS(EXTRACT(EPOCH FROM (COALESCE(started_at, created_at) - %s))) ASC
            LIMIT 1
            """,
            (rec["snapshot_id"], rec["provider"], captured_at, captured_at, captured_at),
        )
        row = cur.fetchone()
        if row:
            rec["attempt_id"] = int(row[0])

    # 8. Enrich canonical game metadata & compute pre_kickoff from sports.data
    if rec.get("sports_data_id"):
        cur.execute(
            """
            SELECT sport, date, home_team, away_team, COALESCE(start_time_confirmed, FALSE)
            FROM sports.data
            WHERE id = %s
            """,
            (int(rec["sports_data_id"]),),
        )
        row = cur.fetchone()
        if row:
            g_sport, g_date, g_home, g_away, confirmed = row
            if g_sport:
                rec["sport"] = str(g_sport).upper()
            rec["game_date"] = g_date
            rec["home_team"] = g_home
            rec["away_team"] = g_away
            # Respect Betsy's 12:00 AM placeholder rule: only compute pre_kickoff on non-midnight times
            if g_date is not None and not (g_date.hour == 0 and g_date.minute == 0 and g_date.second == 0):
                g_date_ny = g_date.replace(tzinfo=NY_TZ)
                mins = (g_date_ny - captured_at.astimezone(NY_TZ)).total_seconds() / 60.0
                rec["minutes_to_kickoff"] = round(mins, 2)
                rec["pre_kickoff"] = bool(mins > 0)

    # 9. Build frozen replay markdown using canonical linked team/game metadata
    rec["frozen_search_markdown"] = build_frozen_search_markdown(
        selection_text=rec.get("selection_text"),
        sport=rec.get("sport"),
        away_team=rec.get("away_team"),
        home_team=rec.get("home_team"),
        game_date=rec.get("game_date") or rec.get("_game_date_hint"),
        captured_at=captured_at,
        search_results=rec.get("search_results") or [],
    )
    return rec


def upsert_record_db(cur, rec: Dict[str, Any]) -> None:
    cur.execute(
        """
        INSERT INTO sports.web_search_snapshots (
            conversation_id, captured_at, captured_date, source_host,
            sports_data_id, snapshot_id, attempt_id, mid,
            sport, game_date, home_team, away_team, selection_text, is_prop,
            provider, model, pre_kickoff, minutes_to_kickoff,
            search_count, queries, search_results, frozen_search_markdown,
            final_score, final_response,
            input_tokens, output_tokens, cache_read_tokens,
            prompt_sha256, transcript_path, lake_file, updated_at
        ) VALUES (
            %s, %s, %s, %s,
            %s, %s::uuid, %s, %s,
            %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s,
            %s, %s, %s,
            %s, %s, %s, NOW()
        )
        ON CONFLICT (conversation_id) DO UPDATE SET
            sports_data_id         = COALESCE(EXCLUDED.sports_data_id, sports.web_search_snapshots.sports_data_id),
            snapshot_id            = COALESCE(EXCLUDED.snapshot_id, sports.web_search_snapshots.snapshot_id),
            attempt_id             = COALESCE(EXCLUDED.attempt_id, sports.web_search_snapshots.attempt_id),
            mid                    = COALESCE(EXCLUDED.mid, sports.web_search_snapshots.mid),
            sport                  = COALESCE(EXCLUDED.sport, sports.web_search_snapshots.sport),
            game_date              = COALESCE(EXCLUDED.game_date, sports.web_search_snapshots.game_date),
            home_team              = COALESCE(EXCLUDED.home_team, sports.web_search_snapshots.home_team),
            away_team              = COALESCE(EXCLUDED.away_team, sports.web_search_snapshots.away_team),
            selection_text         = COALESCE(EXCLUDED.selection_text, sports.web_search_snapshots.selection_text),
            is_prop                = EXCLUDED.is_prop OR sports.web_search_snapshots.is_prop,
            provider               = COALESCE(NULLIF(EXCLUDED.provider, 'unknown'), sports.web_search_snapshots.provider),
            model                  = COALESCE(EXCLUDED.model, sports.web_search_snapshots.model),
            pre_kickoff            = COALESCE(EXCLUDED.pre_kickoff, sports.web_search_snapshots.pre_kickoff),
            minutes_to_kickoff     = COALESCE(EXCLUDED.minutes_to_kickoff, sports.web_search_snapshots.minutes_to_kickoff),
            search_count           = GREATEST(EXCLUDED.search_count, sports.web_search_snapshots.search_count),
            queries                = CASE WHEN EXCLUDED.search_count >= sports.web_search_snapshots.search_count THEN EXCLUDED.queries ELSE sports.web_search_snapshots.queries END,
            search_results         = CASE WHEN EXCLUDED.search_count >= sports.web_search_snapshots.search_count THEN EXCLUDED.search_results ELSE sports.web_search_snapshots.search_results END,
            frozen_search_markdown = CASE WHEN EXCLUDED.search_count >= sports.web_search_snapshots.search_count THEN EXCLUDED.frozen_search_markdown ELSE sports.web_search_snapshots.frozen_search_markdown END,
            final_score            = COALESCE(EXCLUDED.final_score, sports.web_search_snapshots.final_score),
            final_response         = COALESCE(NULLIF(EXCLUDED.final_response, ''), sports.web_search_snapshots.final_response),
            lake_file              = COALESCE(EXCLUDED.lake_file, sports.web_search_snapshots.lake_file),
            updated_at             = NOW();
        """,
        (
            rec["conversation_id"],
            rec["captured_at"],
            rec["captured_date"],
            rec["source_host"],
            rec.get("sports_data_id"),
            rec.get("snapshot_id"),
            rec.get("attempt_id"),
            rec.get("mid"),
            rec.get("sport"),
            rec.get("game_date"),
            rec.get("home_team"),
            rec.get("away_team"),
            rec.get("selection_text"),
            bool(rec.get("is_prop")),
            rec.get("provider"),
            rec.get("model"),
            rec.get("pre_kickoff"),
            rec.get("minutes_to_kickoff"),
            int(rec.get("search_count") or 0),
            Json(rec.get("queries") or []),
            Json(rec.get("search_results") or []),
            rec.get("frozen_search_markdown") or "",
            rec.get("final_score"),
            rec.get("final_response"),
            rec.get("input_tokens"),
            rec.get("output_tokens"),
            rec.get("cache_read_tokens"),
            rec.get("prompt_sha256"),
            rec.get("transcript_path"),
            rec.get("lake_file"),
        ),
    )

    # Also backfill ModelAnalysisAttempt.conversation_id when matched & blank
    if rec.get("attempt_id"):
        cur.execute(
            """
            UPDATE public.sports_modelanalysisattempt
            SET conversation_id = %s
            WHERE id = %s
              AND (conversation_id IS NULL OR conversation_id = '')
            """,
            (rec["conversation_id"], int(rec["attempt_id"])),
        )


def serialize_for_jsonl(rec: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in rec.items():
        if k.startswith("_"):
            continue
        if isinstance(v, (dt.datetime, dt.date)):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


class DailyJsonlLakeWriter:
    """Thread/process-safe, deduplicating daily JSONL writer for `data_lake/web_search/`."""

    def __init__(self, lake_dir: Path = LAKE_DIR):
        self.lake_dir = Path(lake_dir)
        self.lake_dir.mkdir(parents=True, exist_ok=True)
        self._seen_by_file: Dict[Path, Set[str]] = {}

    def _load_seen(self, path: Path) -> Set[str]:
        if path in self._seen_by_file:
            return self._seen_by_file[path]
        seen: Set[str] = set()
        if path.is_file():
            with path.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        cid = json.loads(line).get("conversation_id")
                        if cid:
                            seen.add(str(cid))
                    except Exception:
                        pass
        self._seen_by_file[path] = seen
        return seen

    def write_record(self, rec: Dict[str, Any], force_rewrite: bool = False) -> bool:
        captured_date = rec["captured_date"]
        date_str = captured_date.isoformat() if isinstance(captured_date, dt.date) else str(captured_date)[:10]
        target = self.lake_dir / f"web_search_{date_str}.jsonl"
        lock_path = self.lake_dir / ".web_search_lake.lock"

        with lock_path.open("a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                seen = self._load_seen(target)
                cid = str(rec["conversation_id"])
                if cid in seen and not force_rewrite:
                    return False
                payload = json.dumps(serialize_for_jsonl(rec), ensure_ascii=False)
                if cid in seen and force_rewrite and target.is_file():
                    existing_lines = []
                    with target.open("r", encoding="utf-8", errors="ignore") as rf:
                        for line in rf:
                            s = line.strip()
                            if not s:
                                continue
                            try:
                                if str(json.loads(s).get("conversation_id")) == cid:
                                    continue
                            except Exception:
                                pass
                            existing_lines.append(s)
                    existing_lines.append(payload)
                    tmp = target.with_suffix(".jsonl.tmp")
                    tmp.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")
                    os.replace(tmp, target)
                else:
                    with target.open("a", encoding="utf-8") as wf:
                        wf.write(payload + "\n")
                    seen.add(cid)
                return True
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def fetch_existing_conversation_ids(conn) -> Set[str]:
    with conn.cursor() as cur:
        cur.execute("SELECT conversation_id FROM sports.web_search_snapshots")
        return {str(r[0]) for r in cur.fetchall()}


def ingest_single_conversation(
    conversation_id: str,
    brain_root: Path = DEFAULT_BRAIN_ROOT,
    source_host: Optional[str] = None,
    attempt_id: Optional[int] = None,
    snapshot_id: Optional[str] = None,
    sports_data_id: Optional[int] = None,
    mid: Optional[int] = None,
    provider: Optional[str] = None,
    dry_run: bool = False,
    dsn: Optional[str] = None,
    lake_dir: Path = LAKE_DIR,
    ignore_pause: bool = False,
) -> Optional[Dict[str, Any]]:
    if not dry_run and not ignore_pause and is_web_search_snapshots_paused():
        return None
    t_path = Path(brain_root) / conversation_id / ".system_generated" / "logs" / "transcript_full.jsonl"
    if not t_path.is_file():
        return None
    lines = t_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    rec = parse_transcript_lines(
        lines,
        conversation_id=conversation_id,
        source_host=source_host or detect_source_host(),
        transcript_path=str(t_path),
        require_betsy_prompt=False,
        require_search_web=True,
    )
    if not rec:
        return None

    if attempt_id:
        rec["attempt_id"] = int(attempt_id)
    if snapshot_id:
        rec["snapshot_id"] = str(snapshot_id)
    if sports_data_id:
        rec["sports_data_id"] = int(sports_data_id)
    if mid:
        rec["mid"] = int(mid)
    if provider:
        rec["provider"] = str(provider)

    if dry_run:
        return rec

    conn = get_db_connection(dsn)
    try:
        ensure_web_search_table(conn)
        with conn.cursor() as cur:
            link_record_to_db(cur, rec)
            upsert_record_db(cur, rec)
        writer = DailyJsonlLakeWriter(lake_dir=lake_dir)
        writer.write_record(rec, force_rewrite=True)
        return rec
    finally:
        conn.close()


def sync_local_brain(
    brain_root: Path = DEFAULT_BRAIN_ROOT,
    source_host: Optional[str] = None,
    force: bool = False,
    dry_run: bool = False,
    dsn: Optional[str] = None,
    lake_dir: Path = LAKE_DIR,
    limit: Optional[int] = None,
) -> Dict[str, int]:
    host_label = source_host or detect_source_host()
    conn = get_db_connection(dsn)
    try:
        ensure_web_search_table(conn)
        existing_cids = set() if force else fetch_existing_conversation_ids(conn)
        writer = DailyJsonlLakeWriter(lake_dir=lake_dir)

        pattern = str(Path(brain_root) / "*" / ".system_generated" / "logs" / "transcript_full.jsonl")
        paths = sorted(glob.glob(pattern), key=os.path.getmtime)

        stats = {
            "scanned": 0,
            "skipped_existing": 0,
            "ingested": 0,
            "linked_game": 0,
            "searches_total": 0,
            "jsonl_written": 0,
        }

        with conn.cursor() as cur:
            for p_str in paths:
                p = Path(p_str)
                cid = p.parts[-4]
                stats["scanned"] += 1
                if cid in existing_cids:
                    stats["skipped_existing"] += 1
                    continue
                try:
                    raw = p.read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    continue
                if "search_web" not in raw and "read_url_content" not in raw:
                    continue

                rec = parse_transcript_lines(
                    raw.splitlines(),
                    conversation_id=cid,
                    source_host=host_label,
                    transcript_path=p_str,
                    require_betsy_prompt=True,
                    require_search_web=True,
                )
                if not rec:
                    continue

                link_record_to_db(cur, rec)
                if not dry_run:
                    upsert_record_db(cur, rec)
                    if writer.write_record(rec, force_rewrite=force):
                        stats["jsonl_written"] += 1

                stats["ingested"] += 1
                stats["searches_total"] += int(rec.get("search_count") or 0)
                if rec.get("sports_data_id"):
                    stats["linked_game"] += 1

                if limit and stats["ingested"] >= limit:
                    break

        return stats
    finally:
        conn.close()


REMOTE_STREAM_SCRIPT = r"""
import glob, json, os, pathlib, sys

skip_ids = set(line.strip() for line in sys.stdin if line.strip())
brain_root = os.path.expanduser("~/.gemini/antigravity-cli/brain")
paths = sorted(
    glob.glob(os.path.join(brain_root, "*", ".system_generated", "logs", "transcript_full.jsonl")),
    key=os.path.getmtime,
)
markers = (
    "Target Selection:",
    "Target Pick Under Evaluation:",
    "Fundamental & Blinded-KNN",
    "CRITICAL ANTI-BIAS",
    "CRITICAL SPLITS-FREE HANDICAPPING",
    "MAD_GOOD_BET",
    "VERY_BAD_BET",
    "Prediction Score:",
    "splits-free fundamental",
    "Betting Splits",
    "Game ID:",
    "sports_data_id",
)
for p_str in paths:
    p = pathlib.Path(p_str)
    cid = p.parts[-4]
    if cid in skip_ids:
        continue
    try:
        raw = p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        continue
    if "search_web" not in raw and "read_url_content" not in raw:
        continue
    lines = raw.splitlines()
    if not lines:
        continue
    try:
        u = str(json.loads(lines[0]).get("content") or "")
    except Exception:
        continue
    if not any(m in u for m in markers):
        continue
    sys.stdout.write(json.dumps({"cid": cid, "path": p_str, "lines": lines}) + "\n")
"""


def sync_remote_ssh_brain(
    ssh_host: str,
    force: bool = False,
    dry_run: bool = False,
    dsn: Optional[str] = None,
    lake_dir: Path = LAKE_DIR,
) -> Dict[str, int]:
    conn = get_db_connection(dsn)
    try:
        ensure_web_search_table(conn)
        existing_cids = set() if force else fetch_existing_conversation_ids(conn)
        writer = DailyJsonlLakeWriter(lake_dir=lake_dir)

        skip_payload = "\n".join(sorted(existing_cids)) + ("\n" if existing_cids else "")
        b64_script = base64.b64encode(REMOTE_STREAM_SCRIPT.encode("utf-8")).decode("ascii")
        remote_cmd = f"python3 -c \"import base64; exec(base64.b64decode('{b64_script}').decode('utf-8'))\""
        res = subprocess.run(
            [
                "ssh",
                "-o", "ConnectTimeout=8",
                "-o", "BatchMode=yes",
                ssh_host,
                remote_cmd,
            ],
            input=skip_payload,
            capture_output=True,
            text=True,
            timeout=180,
        )
        if res.returncode != 0:
            raise RuntimeError(f"SSH sync from {ssh_host} failed ({res.returncode}): {res.stderr.strip()}")

        stats = {
            "remote_host": ssh_host,
            "received": 0,
            "ingested": 0,
            "linked_game": 0,
            "searches_total": 0,
            "jsonl_written": 0,
        }

        with conn.cursor() as cur:
            for line in res.stdout.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    pkt = json.loads(line)
                except Exception:
                    continue
                stats["received"] += 1
                rec = parse_transcript_lines(
                    pkt.get("lines") or [],
                    conversation_id=str(pkt["cid"]),
                    source_host=ssh_host,
                    transcript_path=f"{ssh_host}:{pkt.get('path', '')}",
                    require_betsy_prompt=True,
                    require_search_web=True,
                )
                if not rec:
                    continue
                link_record_to_db(cur, rec)
                if not dry_run:
                    upsert_record_db(cur, rec)
                    if writer.write_record(rec, force_rewrite=force):
                        stats["jsonl_written"] += 1
                stats["ingested"] += 1
                stats["searches_total"] += int(rec.get("search_count") or 0)
                if rec.get("sports_data_id"):
                    stats["linked_game"] += 1
        return stats
    finally:
        conn.close()


def export_frozen_replay(
    sports_data_id: Optional[int] = None,
    snapshot_id: Optional[str] = None,
    conversation_id: Optional[str] = None,
    pre_kickoff_only: bool = True,
    dsn: Optional[str] = None,
) -> str:
    """
    Returns a clean, deduplicated frozen web-search dossier from `sports.web_search_snapshots`
    ready to inject into any LLM with live web search disabled.
    """
    conn = get_db_connection(dsn)
    try:
        ensure_web_search_table(conn)
        clauses: List[str] = []
        params: List[Any] = []
        if conversation_id:
            clauses.append("conversation_id = %s")
            params.append(conversation_id)
        elif snapshot_id:
            clauses.append("snapshot_id = %s::uuid")
            params.append(snapshot_id)
        elif sports_data_id is not None:
            clauses.append("sports_data_id = %s")
            params.append(int(sports_data_id))
        else:
            raise ValueError("Provide --sports-data-id, --snapshot-id, or --conversation-id.")

        if pre_kickoff_only and not conversation_id:
            clauses.append("(pre_kickoff IS TRUE OR pre_kickoff IS NULL)")

        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT conversation_id, captured_at, sport, game_date, home_team, away_team,
                       selection_text, provider, model, pre_kickoff, minutes_to_kickoff,
                       search_results
                FROM sports.web_search_snapshots
                WHERE {' AND '.join(clauses)}
                ORDER BY captured_at ASC
                """,
                params,
            )
            rows = cur.fetchall()

        if not rows:
            return ""

        # Deduplicate identical search queries while preserving chronological pre-kickoff order
        merged_results: List[Dict[str, Any]] = []
        seen_q: Set[str] = set()
        first = rows[0]
        last_captured = rows[-1][1]
        for row in rows:
            for sr in row[11] or []:
                q_norm = re.sub(r"\s+", " ", (sr.get("query") or "").strip().lower())
                if q_norm and q_norm in seen_q:
                    continue
                if q_norm:
                    seen_q.add(q_norm)
                merged_results.append(sr)

        return build_frozen_search_markdown(
            selection_text=first[6],
            sport=first[2],
            away_team=first[5],
            home_team=first[4],
            game_date=first[3],
            captured_at=last_captured,
            search_results=merged_results,
        )
    finally:
        conn.close()


def print_stats(dsn: Optional[str] = None) -> None:
    conn = get_db_connection(dsn)
    try:
        ensure_web_search_table(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) AS runs,
                    COALESCE(SUM(search_count), 0) AS total_searches,
                    COUNT(DISTINCT sports_data_id) AS distinct_games,
                    COUNT(*) FILTER (WHERE sports_data_id IS NOT NULL) AS linked_game_runs,
                    COUNT(*) FILTER (WHERE snapshot_id IS NOT NULL) AS linked_snapshot_runs,
                    COUNT(*) FILTER (WHERE mid IS NOT NULL) AS linked_mid_runs,
                    COUNT(*) FILTER (WHERE pre_kickoff IS TRUE) AS pre_kickoff_runs,
                    COUNT(*) FILTER (WHERE pre_kickoff IS FALSE) AS live_or_post_runs,
                    MIN(captured_at) AS earliest,
                    MAX(captured_at) AS latest
                FROM sports.web_search_snapshots
                """
            )
            r = cur.fetchone()
            print("=== sports.web_search_snapshots Summary ===")
            print(f"  Total runs archived : {r[0]} ({r[1]} verbatim web searches)")
            print(f"  Distinct games      : {r[2]} (game-linked: {r[3]} | snapshot-linked: {r[4]} | mid-linked: {r[5]})")
            print(f"  Timing breakdown    : pre_kickoff={r[6]} | live/post={r[7]} | unknown={r[0] - r[6] - r[7]}")
            print(f"  Date span (UTC)     : {r[8]} .. {r[9]}")

            cur.execute(
                """
                SELECT source_host, COUNT(*), COALESCE(SUM(search_count), 0)
                FROM sports.web_search_snapshots
                GROUP BY source_host ORDER BY 2 DESC
                """
            )
            print("  By source_host      :", [(x[0], x[1], int(x[2])) for x in cur.fetchall()])

            cur.execute(
                """
                SELECT COALESCE(sport, 'UNKNOWN'), COUNT(*), COUNT(DISTINCT sports_data_id)
                FROM sports.web_search_snapshots
                GROUP BY 1 ORDER BY 2 DESC LIMIT 12
                """
            )
            print("  By sport (runs,gids):", cur.fetchall())

            cur.execute(
                """
                SELECT COALESCE(model, 'unknown'), COUNT(*), COALESCE(SUM(search_count), 0)
                FROM sports.web_search_snapshots
                GROUP BY 1 ORDER BY 2 DESC LIMIT 10
                """
            )
            print("  By model            :", [(x[0], x[1], int(x[2])) for x in cur.fetchall()])

        lake_files = sorted(LAKE_DIR.glob("web_search_*.jsonl")) if LAKE_DIR.is_dir() else []
        total_bytes = sum(f.stat().st_size for f in lake_files)
        print(f"  JSONL lake files    : {len(lake_files)} files ({total_bytes / (1024 * 1024):.2f} MB) in {LAKE_DIR}")
    finally:
        conn.close()


def extract_agy_json_and_capture(
    raw_json_path: Path,
    out_text_path: Path,
    out_cid_path: Optional[Path] = None,
    provider: Optional[str] = None,
    attempt_id: Optional[int] = None,
    snapshot_id: Optional[str] = None,
    sports_data_id: Optional[int] = None,
    mid: Optional[int] = None,
    capture: bool = True,
) -> int:
    """
    Parses stdout from `agy --print ... --output-format json`.
    - Writes extracted response text to `out_text_path` (falls back to raw text if non-JSON).
    - Writes `conversation_id` to `out_cid_path` if present.
    - Immediately captures verbatim `search_web` steps into Postgres + `data_lake/web_search/`.
    - Returns 0 if a non-empty, non-error response was extracted, else 1.
    """
    if not raw_json_path.is_file():
        return 1
    raw = raw_json_path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return 1

    conv_id = ""
    response_text = ""
    parsed_ok = False

    # agy --output-format json outputs a single JSON object (possibly with leading log lines)
    json_candidates = [raw]
    for line in reversed(raw.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            json_candidates.append(s)
            break

    for cand in json_candidates:
        try:
            data = json.loads(cand)
            if isinstance(data, dict) and ("response" in data or "status" in data or "conversation_id" in data):
                parsed_ok = True
                if str(data.get("status") or "").upper() == "ERROR":
                    err_msg = str(data.get("error") or "agy returned ERROR status")
                    print(f"[web_search_lake] agy JSON error: {err_msg}", file=sys.stderr)
                    return 1
                conv_id = str(data.get("conversation_id") or "").strip()
                response_text = str(data.get("response") or data.get("text") or "").strip()
                break
        except Exception:
            continue

    if not parsed_ok:
        # Graceful fallback if output was plain text
        response_text = raw

    if not response_text:
        return 1

    out_text_path.write_text(response_text + "\n", encoding="utf-8")
    if out_cid_path and conv_id:
        try:
            out_cid_path.write_text(conv_id + "\n", encoding="utf-8")
        except Exception:
            pass

    if capture and conv_id and not is_web_search_snapshots_paused():
        try:
            rec = ingest_single_conversation(
                conversation_id=conv_id,
                attempt_id=attempt_id,
                snapshot_id=snapshot_id,
                sports_data_id=sports_data_id,
                mid=mid,
                provider=provider,
            )
            if rec:
                print(
                    f"[web_search_lake] Frozen {rec['search_count']} search(es) for cid={conv_id[:8]} "
                    f"(game_id={rec.get('sports_data_id')}, pre_kickoff={rec.get('pre_kickoff')})",
                    file=sys.stderr,
                )
        except Exception as exc:
            print(f"[web_search_lake] Warning capturing cid={conv_id}: {exc}", file=sys.stderr)

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture, backfill, and replay frozen web_search results.")
    parser.add_argument("--sync", action="store_true", help="Incrementally sync unseen agy transcripts into DB + data_lake/web_search/")
    parser.add_argument("--ssh-host", action="append", default=[], help="Also sync unseen transcripts from remote host over SSH (e.g. --ssh-host betsy)")
    parser.add_argument("--brain-root", default=str(DEFAULT_BRAIN_ROOT), help="Local agy brain root directory")
    parser.add_argument("--source-host", default=None, help="Override source_host label")
    parser.add_argument("--force", action="store_true", help="Re-parse and refresh already-indexed conversation_ids")
    parser.add_argument("--dry-run", action="store_true", help="Parse and link without writing to DB or JSONL")
    parser.add_argument("--unpaused", action="store_true", help="Override WEB_SEARCH_SNAPSHOTS_PAUSED=1 for manual runs")
    parser.add_argument("--limit", type=int, default=None, help="Max new conversations to ingest")

    # Helper mode for shell wrappers using `agy --output-format json`
    parser.add_argument("--extract-agy-json", default=None, help="Extract response & conversation_id from agy JSON output file and capture searches")
    parser.add_argument("--out-text", default=None, help="Output text path for --extract-agy-json")
    parser.add_argument("--out-cid", default=None, help="Output conversation_id path for --extract-agy-json")

    # Single-conversation real-time capture mode
    parser.add_argument("--conversation-id", default=None, help="Ingest one specific agy conversation_id immediately")
    parser.add_argument("--attempt-id", type=int, default=None)
    parser.add_argument("--snapshot-id", default=None)
    parser.add_argument("--sports-data-id", type=int, default=None)
    parser.add_argument("--mid", type=int, default=None)
    parser.add_argument("--provider", default=None)

    # Replay & inspection
    parser.add_argument("--export-replay", action="store_true", help="Print clean frozen web search markdown for replay/backtesting")
    parser.add_argument("--include-post-kickoff", action="store_true", help="Include live/post-kickoff searches in --export-replay")
    parser.add_argument("--stats", action="store_true", help="Print archive statistics")
    args = parser.parse_args()

    if args.extract_agy_json:
        if not args.out_text:
            print("--out-text is required with --extract-agy-json", file=sys.stderr)
            return 2
        return extract_agy_json_and_capture(
            raw_json_path=Path(args.extract_agy_json),
            out_text_path=Path(args.out_text),
            out_cid_path=Path(args.out_cid) if args.out_cid else None,
            provider=args.provider,
            attempt_id=args.attempt_id,
            snapshot_id=args.snapshot_id,
            sports_data_id=args.sports_data_id,
            mid=args.mid,
            capture=not args.dry_run,
        )

    if args.export_replay:
        md = export_frozen_replay(
            sports_data_id=args.sports_data_id,
            snapshot_id=args.snapshot_id,
            conversation_id=args.conversation_id,
            pre_kickoff_only=not args.include_post_kickoff,
        )
        if not md:
            print("No matching frozen web search snapshots found.", file=sys.stderr)
            return 1
        print(md, end="")
        return 0

    if args.conversation_id:
        if is_web_search_snapshots_paused() and not args.unpaused and not args.dry_run:
            return 0
        rec = ingest_single_conversation(
            conversation_id=args.conversation_id,
            brain_root=Path(args.brain_root),
            source_host=args.source_host,
            attempt_id=args.attempt_id,
            snapshot_id=args.snapshot_id,
            sports_data_id=args.sports_data_id,
            mid=args.mid,
            provider=args.provider,
            dry_run=args.dry_run,
            ignore_pause=args.unpaused,
        )
        if rec:
            print(
                f"[web_search_lake] Captured {rec['conversation_id']} "
                f"(searches={rec['search_count']}, game_id={rec.get('sports_data_id')}, "
                f"pre_kickoff={rec.get('pre_kickoff')}) -> {rec['lake_file']}"
            )
            return 0
        return 0

    if args.sync:
        if is_web_search_snapshots_paused() and not args.unpaused and not args.dry_run:
            print("[web_search_lake] Paused (WEB_SEARCH_SNAPSHOTS_PAUSED=1); skipping sync.")
            return 0
        local_stats = sync_local_brain(
            brain_root=Path(args.brain_root),
            source_host=args.source_host,
            force=args.force,
            dry_run=args.dry_run,
            limit=args.limit,
        )
        print(f"[web_search_lake] Local sync: {json.dumps(local_stats)}")
        for host in args.ssh_host:
            try:
                remote_stats = sync_remote_ssh_brain(
                    ssh_host=host,
                    force=args.force,
                    dry_run=args.dry_run,
                )
                print(f"[web_search_lake] Remote sync ({host}): {json.dumps(remote_stats)}")
            except Exception as exc:
                print(f"[web_search_lake] Warning: remote sync from {host} failed: {exc}", file=sys.stderr)

    if args.stats or (not args.sync and not args.conversation_id and not args.export_replay):
        print_stats()

    return 0


if __name__ == "__main__":
    sys.exit(main())
