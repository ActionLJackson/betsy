#!/usr/bin/env python3
"""
matchup_dedup_ai.py
-------------------
Shared bidirectional duplicate-prevention resolver so Covers.com (`update_covers.py`)
and DraftKings (`dk_splits_db.py` / `update_dk_circa_browser.py`) can seed and upsert
games interchangeably as far in advance as possible without ever creating duplicate rows.

1. Fast deterministic matching:
   - Expands `sports.team_translations`, directional abbreviations (`N Iowa` <-> `Northern Iowa`),
     `ST` <-> `State`, pro city/nickname pairs (`Colts` <-> `Indianapolis Colts`), and college
     mascot-stripped roots (`Lindenwood` <-> `Lindenwood Lions`).
2. `ayy` / `agy` disambiguation fallback:
   - Whenever an incoming game (`X vs Y` on `date`) does not deterministically match, checks
     unlinked candidate games on `date ± 1 day` in `sports.data` by asking `agy`:
       "Is '<X> vs <Y>' (<sport> on <date>) the same game as which one of these options: ...?"
   - Saves any matched aliases into `sports.team_translations` so future runs match in 0ms.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

DEDUP_CACHE_PATH = Path("/tmp/betsy_matchup_dedup_cache.json")
_AGY_CALLS_THIS_PROCESS = 0
_AGY_MAX_PER_PROCESS = int(os.environ.get("BETSY_DEDUP_AGY_MAX", "30"))

COMMON_COLLEGE_MASCOTS = {
    "aggies", "anteaters", "aztecs", "badgers", "bearcats", "bears", "bearkats", "beavers",
    "bengals", "billikens", "bison", "blazers", "blue", "bluejays", "bobcats", "boilermakers",
    "bonnies", "broncos", "bruins", "buccaneers", "buckeyes", "bulldogs", "bulls", "camels",
    "cardinals", "catamounts", "cavaliers", "chanticleers", "chargers", "chippewas", "colonials",
    "colonels", "commodores", "cornhuskers", "cougars", "cowboys", "coyotes", "crimson",
    "crusaders", "cyclones", "deacons", "demon", "demons", "devils", "dolphins", "dons",
    "dragons", "ducks", "dukes", "eagles", "explorers", "falcons", "fighting", "flames",
    "flashes", "flyers", "friars", "gaels", "gators", "gauchos", "golden", "gophers",
    "governors", "great", "green", "greyhounds", "griffins", "grizzlies", "hatters",
    "hawkeyes", "hawks", "highlanders", "hilltoppers", "hokies", "hoosiers", "hornets",
    "hoyas", "hurricanes", "huskies", "ichabods", "illini", "islanders", "jaguars", "jaspers",
    "javelinas", "jayhawks", "kangaroos", "knights", "lakers", "lancers", "leathernecks",
    "leopards", "lions", "lobos", "longhorns", "lumberjacks", "mastodons", "matadors",
    "mavericks", "mean", "midshipmen", "miners", "minutemen", "mocs", "monarchs",
    "mountaineers", "musketeers", "mustangs", "norse", "orangemen", "ospreys", "owls",
    "paladins", "panthers", "patriots", "peacocks", "penguins", "phoenix", "pilots",
    "pioneers", "pirates", "pride", "privateers", "purple", "quakers", "racers", "ragin",
    "raiders", "ramblers", "rams", "rattlers", "razorbacks", "rebels", "red", "redbirds",
    "redhawks", "redstorm", "retrievers", "revolutionaries", "river", "roadrunners",
    "rockets", "royals", "running", "saints", "salukis", "scarlet", "seahawks", "seawolves",
    "seminoles", "sharks", "shockers", "skyhawks", "sooners", "spartans", "spiders", "stag",
    "stags", "storm", "sun", "sycamores", "tar", "terrapins", "terriers", "texans",
    "thunderbirds", "thundering", "tide", "tigers", "titans", "tommies", "toreros", "tribe",
    "tritons", "trojans", "ute", "utes", "vandals", "vaqueros", "Vaqueros", "vikings",
    "volunteers", "warhawks", "warriors", "wave", "wildcats", "wolf", "wolfpack",
    "wolverines", "wolves", "yellow", "zips",
}

COLLEGE_SCHOOL_ACRONYMS = {
    "uab": "alabama birmingham",
    "alabamabirmingham": "uab",
    "gw": "george washington",
    "geowashington": "george washington",
    "wku": "western kentucky",
    "wkentucky": "western kentucky",
    "utsa": "texas san antonio",
    "texassanantonio": "utsa",
    "utep": "texas el paso",
    "texaselpaso": "utep",
    "unlv": "nevada las vegas",
    "vcu": "virginia commonwealth",
    "vacommonwealth": "virginia commonwealth",
    "ucf": "central florida",
    "centralflorida": "ucf",
    "fiu": "florida international",
    "floridaintl": "florida international",
    "fau": "florida atlantic",
    "smu": "southern methodist",
    "tcu": "texas christian",
    "lsu": "louisiana state",
    "byu": "brigham young",
    "uic": "illinois chicago",
    "umbc": "maryland baltimore county",
    "utrgv": "texas rio grande valley",
    "liu": "long island",
}


def canonicalize_school_or_team(name: str, sport: str = "") -> Set[str]:
    """Produces normalized alphanumeric keys including directional expansion and mascot stripping."""
    if not name:
        return set()
    raw = re.sub(r"\s*\(N\)\s*$", "", name.strip(), flags=re.IGNORECASE).strip()
    variants = {raw}

    # Expand leading/token directional abbreviations: N -> Northern, S -> Southern, E -> Eastern, W -> Western, C -> Central
    dir_expanded = raw
    for pat, full in (
        (r"^N\.?\s+", "Northern "),
        (r"^S\.?\s+", "Southern "),
        (r"^E\.?\s+", "Eastern "),
        (r"^W\.?\s+", "Western "),
        (r"^C\.?\s+", "Central "),
        (r"\bSt\.?(?=\s|$)", "State"),
        (r"\bST(?=\s|$)", "State"),
        (r"\bIntl\b", "International"),
        (r"\bL\.?A\.?\b", "Los Angeles"),
        (r"\bN\.?Y\.?\b", "New York"),
        (r"^MS\s+(?=State|St\b)", "Mississippi "),
        (r"\bMiddle\s+(?:TN|Tenn\.?)(?:\s+State|\s+ST)?\b", "Middle Tennessee State"),
        (r"\bMiami[\s\-]+(?:FL|Fla\.?|Florida)\b", "Miami Florida"),
        (r"\bMiami[\s\-]+(?:OH|Ohio)\b", "Miami Ohio"),
        (r"\bOle\s+Miss\b", "Mississippi"),
        (r"\bVA\s+Commonwealth\b", "Virginia Commonwealth"),
    ):
        dir_expanded = re.sub(pat, full, dir_expanded, flags=re.IGNORECASE)
    variants.add(dir_expanded)

    # Strip trailing mascot word(s) for college sports (or general multi-word names)
    sp_up = (sport or "").upper()
    for v in list(variants):
        toks = v.split()
        while len(toks) >= 2 and toks[-1].lower().strip("().") in COMMON_COLLEGE_MASCOTS:
            toks = toks[:-1]
            variants.add(" ".join(toks))
        if sp_up in ("NFL", "NBA", "WNBA", "MLB", "NHL") and len(v.split()) >= 2:
            # Also include standalone mascot nickname (e.g. "Indianapolis Colts" -> "Colts", "Trail Blazers" -> "Trailblazers")
            last_tok = v.split()[-1]
            if len(last_tok) >= 4:
                variants.add(last_tok)
            if "trail blazers" in v.lower():
                variants.add("Trailblazers")

    keys = set()
    for v in variants:
        v_st = re.sub(r"\b(?:st|state)\b", "state", v.lower())
        k = re.sub(r"[^a-z0-9]", "", v_st)
        if k:
            keys.add(k)
            if k in COLLEGE_SCHOOL_ACRONYMS:
                alt_k = re.sub(r"[^a-z0-9]", "", COLLEGE_SCHOOL_ACRONYMS[k])
                if alt_k:
                    keys.add(alt_k)
    return keys


def check_matchup_orientation(
    sport: str,
    db_away: str,
    db_home: str,
    src_away: str,
    src_home: str,
) -> Optional[bool]:
    """
    Compares DB `(db_away, db_home)` against incoming `(src_away, src_home)`:
      - Returns `False` if same orientation (`db_away == src_away` and `db_home == src_home`)
      - Returns `True` if inverted/swapped (`db_away == src_home` and `db_home == src_away`, e.g. neutral site)
      - Returns `None` if teams do not deterministically match either way.
    """
    da = canonicalize_school_or_team(db_away or "", sport)
    dh = canonicalize_school_or_team(db_home or "", sport)
    sa = canonicalize_school_or_team(src_away or "", sport)
    sh = canonicalize_school_or_team(src_home or "", sport)
    same = bool((da & sa) and (dh & sh))
    inv = bool((da & sh) and (dh & sa))
    if same and not inv:
        return False
    if inv and not same:
        return True
    if same:
        return False
    return None


def mark_row_neutral_site(cur, row_id: int, sport: str = "") -> None:
    sp_up = (sport or "").strip().upper()
    if not row_id or sp_up in ("TEN", "TENNIS", "UFC", "MMA", "BOX", "BOXING"):
        return
    if _is_logical_replication_subscriber(cur):
        return
    try:
        cur.execute(
            "UPDATE sports.data SET is_neutral_site = TRUE, modified_at = CURRENT_TIMESTAMP WHERE id = %s AND is_neutral_site IS NOT TRUE;",
            (int(row_id),),
        )
    except Exception:
        pass


_SUBSCRIBER_CONN_CACHE: Dict[int, bool] = {}


def _is_logical_replication_subscriber(cur) -> bool:
    conn_id = id(getattr(cur, "connection", cur))
    if conn_id in _SUBSCRIBER_CONN_CACHE:
        return _SUBSCRIBER_CONN_CACHE[conn_id]
    is_sub = False
    try:
        cur.execute("SELECT EXISTS (SELECT 1 FROM pg_subscription WHERE subenabled = TRUE);")
        row = cur.fetchone()
        is_sub = bool(row and row[0])
    except Exception:
        is_sub = False
    _SUBSCRIBER_CONN_CACHE[conn_id] = is_sub
    return is_sub


def save_learned_translation(cur, sport: str, raw_name: str, canonical_name: str, source: str = "agy") -> None:
    r_clean = re.sub(r"\s*\(N\)\s*$", "", (raw_name or "").strip(), flags=re.IGNORECASE).strip()
    c_clean = (canonical_name or "").strip()
    if not r_clean or not c_clean or r_clean.upper() == c_clean.upper():
        return
    # Never insert directly into sports.team_translations on a logical replication subscriber
    # (e.g. betsy:5432), which would cause `conflict=insert_exists` when Primary (15432) replicates!
    if _is_logical_replication_subscriber(cur):
        return
    try:
        cur.execute(
            """
            INSERT INTO sports.team_translations (sport, raw_name, translated_name, source)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (sport, raw_name) DO NOTHING
            """,
            ((sport or "").upper(), r_clean, c_clean, source),
        )
    except Exception:
        pass


def find_existing_matchup_interchangeable(
    cur,
    sport: str,
    game_date: dt.date,
    away_team: str,
    home_team: str,
    raw_away: str = "",
    raw_home: str = "",
    missing_col: Optional[str] = None,
    allow_ai: bool = True,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """
    Searches `sports.data` on `game_date ± 1 day` for an existing game matching
    `(away_team, home_team)` (or swapped neutral-site `(home_team, away_team)`).
    Uses deterministic mascot/directional/translation expansion first, then falls back
    to `agy` (`ayy`-style option matching) when unlinked candidates exist on `game_date`.

    Returns `(matched_row_dict, is_inverted)`.
    """
    global _AGY_CALLS_THIS_PROCESS
    sp = (sport or "").strip().upper()
    if not sp or not away_team or not home_team:
        return None, False

    cur.execute(
        """
        SELECT id, sport, date, away_team, home_team, status, is_final,
               start_time_confirmed, covers_id, covers_matchup_url, dk_id
        FROM sports.data
        WHERE (UPPER(sport) = %s OR LEFT(UPPER(sport), 3) = LEFT(%s, 3))
          AND date::date BETWEEN %s::date - 1 AND %s::date + 1
        ORDER BY
            CASE WHEN date::date = %s::date THEN 0 ELSE 1 END,
            CASE WHEN date::time != '00:00:00' THEN 0 ELSE 1 END,
            id ASC
        """,
        (sp, sp, game_date, game_date, game_date),
    )
    candidates = cur.fetchall()
    if not candidates:
        return None, False

    # Load relevant translations for sport
    cur.execute(
        """
        SELECT raw_name, translated_name
        FROM sports.team_translations
        WHERE UPPER(sport) = %s OR LEFT(UPPER(sport), 3) = LEFT(%s, 3)
        """,
        (sp, sp),
    )
    equiv: Dict[str, set] = {}
    for rn, tn in cur.fetchall():
        if rn and tn:
            ru, tu = rn.strip().upper(), tn.strip().upper()
            equiv.setdefault(ru, set()).update([rn.strip(), tn.strip()])
            equiv.setdefault(tu, set()).update([rn.strip(), tn.strip()])

    def build_keys(*names: str) -> set:
        expanded = set()
        for nm in names:
            if not nm:
                continue
            expanded.add(nm.strip())
            for eq in equiv.get(nm.strip().upper(), set()):
                expanded.add(eq)
                for eq2 in equiv.get(eq.upper(), set()):
                    expanded.add(eq2)
        out = set()
        for item in expanded:
            out.update(canonicalize_school_or_team(item, sp))
        return out

    in_away_keys = build_keys(away_team, raw_away)
    in_home_keys = build_keys(home_team, raw_home)

    def row_to_dict(r) -> Dict[str, Any]:
        return {
            "id": r[0], "sport": r[1], "date": r[2], "away_team": r[3], "home_team": r[4],
            "status": r[5], "is_final": r[6], "start_time_confirmed": r[7],
            "covers_id": r[8], "covers_matchup_url": r[9], "dk_id": r[10],
        }

    # 1. Deterministic normalized key intersection
    for r in candidates:
        db_a_keys = build_keys(r[3] or "")
        db_h_keys = build_keys(r[4] or "")
        if (in_away_keys & db_a_keys) and (in_home_keys & db_h_keys):
            save_learned_translation(cur, sp, raw_away or away_team, r[3], source="auto_dedup")
            save_learned_translation(cur, sp, raw_home or home_team, r[4], source="auto_dedup")
            return row_to_dict(r), False
        if (in_away_keys & db_h_keys) and (in_home_keys & db_a_keys):
            save_learned_translation(cur, sp, raw_away or away_team, r[4], source="auto_dedup")
            save_learned_translation(cur, sp, raw_home or home_team, r[3], source="auto_dedup")
            mark_row_neutral_site(cur, r[0], sp)
            return row_to_dict(r), True

    # 2. AI (`ayy` / `agy --model gemini-4-neon-medium --effort medium`) option disambiguation
    if not allow_ai or _AGY_CALLS_THIS_PROCESS >= _AGY_MAX_PER_PROCESS:
        return None, False

    # Filter to same-day (or ±1d if midnight placeholder) rows missing the incoming source's ID
    same_day_cands = []
    for r in candidates:
        r_dt = r[2].date() if hasattr(r[2], "date") else game_date
        if abs((r_dt - game_date).days) > 1:
            continue
        if missing_col == "dk_id" and r[10]:
            continue
        if missing_col == "covers_id" and r[8]:
            continue
        same_day_cands.append(r)

    if not same_day_cands:
        return None, False

    disp_a = (raw_away or away_team).strip()
    disp_h = (raw_home or home_team).strip()
    cache_key = f"{sp}|{game_date.isoformat()}|{disp_a.upper()}|{disp_h.upper()}"
    cache: Dict[str, Any] = {}
    try:
        if DEDUP_CACHE_PATH.is_file():
            cache = json.loads(DEDUP_CACHE_PATH.read_text(encoding="utf-8") or "{}")
    except Exception:
        cache = {}

    if cache_key in cache:
        cached_val = cache[cache_key]
        if isinstance(cached_val, dict) and cached_val.get("matched_id"):
            mid_c = int(cached_val["matched_id"])
            for r in same_day_cands:
                if int(r[0]) == mid_c:
                    return row_to_dict(r), bool(cached_val.get("inverted", False))
        return None, False

    agy_bin = shutil.which("agy") or "/usr/local/bin/agy"
    if not os.path.exists(agy_bin):
        return None, False

    options_txt = "\n".join(
        f"{idx}) {r[3]} vs {r[4]} (id={r[0]}, date={r[2]})"
        for idx, r in enumerate(same_day_cands[:35], start=1)
    )
    prompt = (
        f"Is '{disp_a} vs {disp_h}' ({sp} on {game_date.isoformat()}) the same game as any of these options?\n"
        f"{options_txt}\n\n"
        f"Reply ONLY with raw JSON: {{\"matched_id\": <integer id or null>, \"inverted\": <true if away/home are swapped, else false>}}."
    )

    _AGY_CALLS_THIS_PROCESS += 1
    matched_id: Optional[int] = None
    is_inv = False
    try:
        res = subprocess.run(
            [
                agy_bin,
                "--model",
                "gemini-4-neon-medium",
                "--effort",
                "medium",
                "-p",
                prompt,
                "--dangerously-skip-permissions",
            ],
            capture_output=True,
            text=True,
            timeout=40,
            check=False,
        )
        m_json = re.search(r"\{.*\}", (res.stdout or "").strip(), re.DOTALL)
        if m_json:
            parsed = json.loads(m_json.group(0))
            if parsed.get("matched_id") is not None:
                matched_id = int(parsed["matched_id"])
                is_inv = bool(parsed.get("inverted", False))
    except Exception as exc:
        print(f"[matchup_dedup_ai] Warning: {exc}")

    try:
        if len(cache) > 800:
            cache = dict(list(cache.items())[-500:])
        cache[cache_key] = {"matched_id": matched_id, "inverted": is_inv}
        DEDUP_CACHE_PATH.write_text(json.dumps(cache), encoding="utf-8")
    except Exception:
        pass

    if matched_id is not None:
        for r in same_day_cands:
            if int(r[0]) == matched_id:
                db_a, db_h = (r[3] or "").strip(), (r[4] or "").strip()
                tgt_a = db_h if is_inv else db_a
                tgt_h = db_a if is_inv else db_h
                for src_nm, canon_nm in ((disp_a, tgt_a), (away_team, tgt_a), (disp_h, tgt_h), (home_team, tgt_h)):
                    save_learned_translation(cur, sp, src_nm, canon_nm, source="agy")
                if is_inv:
                    mark_row_neutral_site(cur, r[0], sp)
                print(
                    f"  🤖 [matchup_dedup_ai] Matched '{disp_a} @ {disp_h}' -> "
                    f"#{r[0]} '{db_a} @ {db_h}' (inverted={is_inv})"
                )
                return row_to_dict(r), is_inv

    return None, False
