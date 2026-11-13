#!/usr/bin/env python3
"""
update_covers_referees.py
-------------------------
Scrapes Covers.com NBA and NFL referee season Over/Under & foul/penalty crew stats
plus today's / recent game official assignments, storing them in:
  - `sports.referee_stats`
  - `sports.game_referees`

Follows Betsy's Golden Ingestion Rule: NEVER inserts into `sports.data` — only links
to existing `sports.data.id` rows (`UPDATE`/lookup only).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import psycopg2
from bs4 import BeautifulSoup

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    cffi_requests = None
import requests

DSN = os.environ.get("SPORTS_DB_DSN", "dbname=sports user=postgres host=localhost port=5432")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

NBA_TEAM_ALIASES = {
    "atl": "hawks", "bos": "celtics", "bkn": "nets", "brk": "nets", "cha": "hornets",
    "chi": "bulls", "cle": "cavaliers", "dal": "mavericks", "den": "nuggets", "det": "pistons",
    "gsw": "warriors", "gs": "warriors", "hou": "rockets", "ind": "pacers", "lac": "clippers",
    "lal": "lakers", "mem": "grizzlies", "mia": "heat", "mil": "bucks", "min": "timberwolves",
    "nop": "pelicans", "no": "pelicans", "nyk": "knicks", "ny": "knicks", "okc": "thunder",
    "orl": "magic", "phi": "76ers", "phx": "suns", "pho": "suns", "por": "trail blazers",
    "sac": "kings", "sas": "spurs", "sa": "spurs", "tor": "raptors", "uta": "jazz", "was": "wizards",
}

NFL_TEAM_ALIASES = {
    "ari": "cardinals", "atl": "falcons", "bal": "ravens", "buf": "bills", "car": "panthers",
    "chi": "bears", "cin": "bengals", "cle": "browns", "dal": "cowboys", "den": "broncos",
    "det": "lions", "gb": "packers", "gnb": "packers", "hou": "texans", "ind": "colts",
    "jax": "jaguars", "jac": "jaguars", "kc": "chiefs", "lv": "raiders", "lac": "chargers",
    "lar": "rams", "la": "rams", "mia": "dolphins", "min": "vikings", "ne": "patriots",
    "no": "saints", "nyg": "giants", "nyj": "jets", "phi": "eagles", "pit": "steelers",
    "sf": "49ers", "sea": "seahawks", "tb": "buccaneers", "ten": "titans", "was": "commanders",
}


def _http_get(url: str, timeout: int = 12) -> Optional[str]:
    if cffi_requests is not None:
        try:
            r = cffi_requests.get(url, headers=HEADERS, impersonate="chrome120", timeout=timeout)
            if r.status_code == 200 and r.text:
                return r.text
        except Exception:
            pass
    try:
        r2 = requests.get(url, headers=HEADERS, timeout=timeout)
        if r2.status_code == 200 and r2.text:
            return r2.text
    except Exception:
        pass
    return None


def ensure_referee_tables(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS sports.referee_stats (
                id SERIAL PRIMARY KEY,
                sport TEXT NOT NULL,
                season TEXT NOT NULL,
                ref_name TEXT NOT NULL,
                games INTEGER DEFAULT 0,
                over_wins INTEGER DEFAULT 0,
                under_wins INTEGER DEFAULT 0,
                pushes INTEGER DEFAULT 0,
                over_pct DOUBLE PRECISION,
                avg_total_pts DOUBLE PRECISION,
                avg_fouls_or_penalties DOUBLE PRECISION,
                home_ats_pct DOUBLE PRECISION,
                updated_at TIMESTAMPTZ DEFAULT NOW(),
                UNIQUE (sport, season, ref_name)
            );
            CREATE TABLE IF NOT EXISTS sports.game_referees (
                sports_data_id INTEGER PRIMARY KEY,
                sport TEXT NOT NULL,
                game_date TIMESTAMP,
                crew_chief TEXT,
                ref_2 TEXT,
                ref_3 TEXT,
                crew_over_pct DOUBLE PRECISION,
                crew_games INTEGER DEFAULT 0,
                crew_avg_total DOUBLE PRECISION,
                crew_avg_fouls DOUBLE PRECISION,
                source TEXT DEFAULT 'covers_espn',
                updated_at TIMESTAMPTZ DEFAULT NOW()
            );
            """
        )
    conn.commit()


def _parse_ou_record(txt: str) -> Tuple[int, int, int]:
    m = re.search(r"(\d+)\s*-\s*(\d+)(?:\s*-\s*(\d+))?", txt or "")
    if not m:
        return 0, 0, 0
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def scrape_covers_referee_table(sport: str, season_label: str = "2026-27") -> List[Dict[str, Any]]:
    url_map = {
        "NBA": "https://www.covers.com/sport/basketball/nba/referees",
        "NFL": "https://www.covers.com/sport/football/nfl/referees",
    }
    url = url_map.get(sport.upper())
    if not url:
        return []
    html = _http_get(url)
    if not html:
        return []

    soup = BeautifulSoup(html, "lxml")
    out: List[Dict[str, Any]] = []
    for table in soup.find_all("table"):
        headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
        if not headers:
            continue
        for tr in table.find_all("tr"):
            tds = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if len(tds) < 3:
                continue
            name = re.sub(r"\s+", " ", tds[0]).strip()
            if not name or name.lower() in ("referee", "official", "name", "totals"):
                continue
            row_joined = " | ".join(tds)
            ow, uw, pu = 0, 0, 0
            over_pct: Optional[float] = None
            avg_tot: Optional[float] = None
            avg_fouls: Optional[float] = None

            for idx, cell in enumerate(tds[1:], start=1):
                h_lbl = headers[idx] if idx < len(headers) else ""
                if re.match(r"^\d+\s*-\s*\d+", cell) and (ow + uw == 0 or "o/u" in h_lbl or "over" in h_lbl):
                    ow, uw, pu = _parse_ou_record(cell)
                elif "%" in cell and ("o/u" in h_lbl or "over" in h_lbl or over_pct is None):
                    m_pct = re.search(r"(\d+(?:\.\d+)?)\s*%", cell)
                    if m_pct:
                        over_pct = float(m_pct.group(1))
                elif any(k in h_lbl for k in ("pts", "total", "ppg", "comb")):
                    m_num = re.search(r"(\d{2,3}(?:\.\d+)?)", cell)
                    if m_num:
                        avg_tot = float(m_num.group(1))
                elif any(k in h_lbl for k in ("foul", "pen", "pf")):
                    m_num = re.search(r"(\d+(?:\.\d+)?)", cell)
                    if m_num:
                        avg_fouls = float(m_num.group(1))

            games = ow + uw + pu
            if over_pct is None and (ow + uw) > 0:
                over_pct = round(100.0 * ow / (ow + uw), 1)
            if games > 0 or over_pct is not None:
                out.append({
                    "sport": sport.upper(),
                    "season": season_label,
                    "ref_name": name,
                    "games": games,
                    "over_wins": ow,
                    "under_wins": uw,
                    "pushes": pu,
                    "over_pct": over_pct,
                    "avg_total_pts": avg_tot,
                    "avg_fouls_or_penalties": avg_fouls,
                })
    return out


def fetch_espn_game_officials(sport: str, date_yyyymmdd: str) -> List[Dict[str, Any]]:
    """
    Fetches official crew assignments for NBA / NFL games on `date_yyyymmdd` from ESPN's
    scoreboard + game summary API (reliable structured JSON even hours before tipoff and post-game).
    """
    league_path = "basketball/nba" if sport.upper() == "NBA" else "football/nfl"
    sb_url = f"https://site.api.espn.com/apis/site/v2/sports/{league_path}/scoreboard?dates={date_yyyymmdd}"
    try:
        sb = requests.get(sb_url, headers=HEADERS, timeout=10).json()
    except Exception:
        return []

    aliases = NBA_TEAM_ALIASES if sport.upper() == "NBA" else NFL_TEAM_ALIASES
    results: List[Dict[str, Any]] = []
    for ev in sb.get("events", []) or []:
        ev_id = ev.get("id")
        comps = ev.get("competitions") or []
        if not ev_id or not comps:
            continue
        comp = comps[0]
        home_nick, away_nick = "", ""
        for c in comp.get("competitors", []) or []:
            team = c.get("team") or {}
            abbr = (team.get("abbreviation") or "").lower()
            nick = aliases.get(abbr) or (team.get("shortDisplayName") or team.get("name") or "").lower()
            if c.get("homeAway") == "home":
                home_nick = nick
            else:
                away_nick = nick

        # Pull officials from summary endpoint
        sum_url = f"https://site.api.espn.com/apis/site/v2/sports/{league_path}/summary?event={ev_id}"
        officials: List[str] = []
        try:
            sdata = requests.get(sum_url, headers=HEADERS, timeout=8).json()
            for off in (sdata.get("gameInfo") or {}).get("officials", []) or []:
                nm = (off.get("displayName") or off.get("fullName") or "").strip()
                if nm:
                    officials.append(nm)
        except Exception:
            pass

        if officials and home_nick and away_nick:
            results.append({
                "sport": sport.upper(),
                "date_str": date_yyyymmdd,
                "home_nick": home_nick,
                "away_nick": away_nick,
                "officials": officials,
            })
    return results


def sync_referees_and_assignments(days_back: int = 0, days_ahead: int = 1) -> Dict[str, int]:
    counts = {"ref_stats_upserted": 0, "games_linked": 0}
    with psycopg2.connect(DSN) as conn:
        ensure_referee_tables(conn)
        ref_lookup: Dict[Tuple[str, str], Dict[str, Any]] = {}

        for sp in ("NBA", "NFL"):
            rows = scrape_covers_referee_table(sp)
            with conn.cursor() as cur:
                for r in rows:
                    cur.execute(
                        """
                        INSERT INTO sports.referee_stats (
                            sport, season, ref_name, games, over_wins, under_wins, pushes,
                            over_pct, avg_total_pts, avg_fouls_or_penalties, updated_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                        ON CONFLICT (sport, season, ref_name) DO UPDATE SET
                            games = EXCLUDED.games,
                            over_wins = EXCLUDED.over_wins,
                            under_wins = EXCLUDED.under_wins,
                            pushes = EXCLUDED.pushes,
                            over_pct = EXCLUDED.over_pct,
                            avg_total_pts = COALESCE(EXCLUDED.avg_total_pts, sports.referee_stats.avg_total_pts),
                            avg_fouls_or_penalties = COALESCE(EXCLUDED.avg_fouls_or_penalties, sports.referee_stats.avg_fouls_or_penalties),
                            updated_at = NOW()
                        """,
                        (
                            r["sport"], r["season"], r["ref_name"], r["games"],
                            r["over_wins"], r["under_wins"], r["pushes"],
                            r["over_pct"], r["avg_total_pts"], r["avg_fouls_or_penalties"],
                        ),
                    )
                    counts["ref_stats_upserted"] += 1
            conn.commit()

        with conn.cursor() as cur:
            cur.execute(
                "SELECT sport, LOWER(ref_name), over_pct, games, avg_total_pts, avg_fouls_or_penalties FROM sports.referee_stats"
            )
            for sp, rname, opct, gms, atot, afouls in cur.fetchall():
                ref_lookup[(sp.upper(), rname)] = {
                    "over_pct": float(opct) if opct is not None else None,
                    "games": int(gms or 0),
                    "avg_total": float(atot) if atot is not None else None,
                    "avg_fouls": float(afouls) if afouls is not None else None,
                }

        today = datetime.now().date()
        for offset in range(-days_back, days_ahead + 1):
            d = today + timedelta(days=offset)
            d_str = d.strftime("%Y%m%d")
            for sp in ("NBA", "NFL"):
                ev_list = fetch_espn_game_officials(sp, d_str)
                if not ev_list:
                    continue
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id, date, LOWER(home_team), LOWER(away_team)
                        FROM sports.data
                        WHERE UPPER(sport) = %s
                          AND date::date BETWEEN %s::date - INTERVAL '1 day' AND %s::date + INTERVAL '1 day'
                        """,
                        (sp, d.isoformat(), d.isoformat()),
                    )
                    db_games = cur.fetchall()

                    for ev in ev_list:
                        hn, an = ev["home_nick"], ev["away_nick"]
                        matched_id, matched_dt = None, None
                        for gid, gdt, db_h, db_a in db_games:
                            if gdt.date() == d and (hn in db_h or db_h in hn) and (an in db_a or db_a in an):
                                matched_id, matched_dt = gid, gdt
                                break
                        if not matched_id:
                            for gid, gdt, db_h, db_a in db_games:
                                if (hn in db_h or db_h in hn) and (an in db_a or db_a in an):
                                    matched_id, matched_dt = gid, gdt
                                    break
                        if not matched_id:
                            continue

                        offs = ev["officials"]
                        chief = offs[0] if len(offs) >= 1 else None
                        r2 = offs[1] if len(offs) >= 2 else None
                        r3 = offs[2] if len(offs) >= 3 else None

                        # Aggregate weighted crew Over% from Covers referee stats
                        w_sum, g_sum = 0.0, 0
                        tots, fouls = [], []
                        for nm in offs[:3]:
                            st = ref_lookup.get((sp, nm.lower()))
                            if not st:
                                # Fuzzy last-name fallback within sport
                                last = nm.lower().split()[-1]
                                for (k_sp, k_nm), cand in ref_lookup.items():
                                    if k_sp == sp and k_nm.endswith(" " + last):
                                        st = cand
                                        break
                            if st and st["over_pct"] is not None and st["games"] >= 3:
                                w_sum += st["over_pct"] * st["games"]
                                g_sum += st["games"]
                            if st and st.get("avg_total") is not None:
                                tots.append(st["avg_total"])
                            if st and st.get("avg_fouls") is not None:
                                fouls.append(st["avg_fouls"])

                        crew_opct = round(w_sum / g_sum, 1) if g_sum > 0 else None
                        crew_atot = round(sum(tots) / len(tots), 1) if tots else None
                        crew_afouls = round(sum(fouls) / len(fouls), 1) if fouls else None

                        cur.execute(
                            """
                            INSERT INTO sports.game_referees (
                                sports_data_id, sport, game_date, crew_chief, ref_2, ref_3,
                                crew_over_pct, crew_games, crew_avg_total, crew_avg_fouls, updated_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                            ON CONFLICT (sports_data_id) DO UPDATE SET
                                crew_chief = EXCLUDED.crew_chief,
                                ref_2 = EXCLUDED.ref_2,
                                ref_3 = EXCLUDED.ref_3,
                                crew_over_pct = COALESCE(EXCLUDED.crew_over_pct, sports.game_referees.crew_over_pct),
                                crew_games = GREATEST(EXCLUDED.crew_games, sports.game_referees.crew_games),
                                crew_avg_total = COALESCE(EXCLUDED.crew_avg_total, sports.game_referees.crew_avg_total),
                                crew_avg_fouls = COALESCE(EXCLUDED.crew_avg_fouls, sports.game_referees.crew_avg_fouls),
                                updated_at = NOW()
                            """,
                            (
                                matched_id, sp, matched_dt, chief, r2, r3,
                                crew_opct, g_sum, crew_atot, crew_afouls,
                            ),
                        )
                        counts["games_linked"] += 1
                conn.commit()

        # Empirical season fallback / enrichment: compute each referee's O/U record directly from
        # completed NBA & NFL games in sports.data + sports.game_referees whenever Covers lacked rows,
        # then refresh crew_over_pct across sports.game_referees!
        with conn.cursor() as cur:
            cur.execute(
                """
                WITH ref_games AS (
                    SELECT gr.sport,
                           UNNEST(ARRAY[gr.crew_chief, gr.ref_2, gr.ref_3]) AS ref_name,
                           (d.home_score + d.away_score) AS actual_total,
                           COALESCE(d.line_total_dk, d.close_total_pk, d.line_total_mgm) AS total_line
                    FROM sports.game_referees gr
                    JOIN sports.data d ON d.id = gr.sports_data_id
                    WHERE d.is_final IS TRUE
                      AND d.home_score IS NOT NULL AND d.away_score IS NOT NULL
                      AND COALESCE(d.line_total_dk, d.close_total_pk, d.line_total_mgm) IS NOT NULL
                )
                SELECT sport, ref_name,
                       COUNT(*) AS games,
                       COUNT(*) FILTER (WHERE actual_total > total_line) AS over_wins,
                       COUNT(*) FILTER (WHERE actual_total < total_line) AS under_wins,
                       COUNT(*) FILTER (WHERE actual_total = total_line) AS pushes,
                       ROUND(AVG(actual_total)::numeric, 1) AS avg_tot
                FROM ref_games
                WHERE ref_name IS NOT NULL AND ref_name <> ''
                GROUP BY sport, ref_name
                """
            )
            for sp, rname, gms, ow, uw, pu, atot in cur.fetchall():
                dec = ow + uw
                if dec == 0:
                    continue
                opct = round(100.0 * ow / dec, 1)
                cur.execute(
                    """
                    INSERT INTO sports.referee_stats (
                        sport, season, ref_name, games, over_wins, under_wins, pushes, over_pct, avg_total_pts, updated_at
                    ) VALUES (%s, '2026-27', %s, %s, %s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (sport, season, ref_name) DO UPDATE SET
                        games = GREATEST(sports.referee_stats.games, EXCLUDED.games),
                        over_wins = CASE WHEN sports.referee_stats.games <= EXCLUDED.games THEN EXCLUDED.over_wins ELSE sports.referee_stats.over_wins END,
                        under_wins = CASE WHEN sports.referee_stats.games <= EXCLUDED.games THEN EXCLUDED.under_wins ELSE sports.referee_stats.under_wins END,
                        over_pct = CASE WHEN sports.referee_stats.games <= EXCLUDED.games THEN EXCLUDED.over_pct ELSE sports.referee_stats.over_pct END,
                        avg_total_pts = COALESCE(sports.referee_stats.avg_total_pts, EXCLUDED.avg_total_pts),
                        updated_at = NOW()
                    """,
                    (sp, rname, int(gms), int(ow), int(uw), int(pu), opct, float(atot) if atot is not None else None),
                )
                counts["ref_stats_upserted"] += 1

            # Refresh crew_over_pct and crew_games on all sports.game_referees rows
            cur.execute(
                """
                UPDATE sports.game_referees gr
                SET crew_over_pct = sub.w_opct,
                    crew_games = sub.tot_g,
                    crew_avg_total = COALESCE(gr.crew_avg_total, sub.avg_t),
                    updated_at = NOW()
                FROM (
                    SELECT g.sports_data_id,
                           ROUND((SUM(rs.over_pct * rs.games) / NULLIF(SUM(rs.games), 0))::numeric, 1) AS w_opct,
                           SUM(rs.games) AS tot_g,
                           ROUND(AVG(rs.avg_total_pts)::numeric, 1) AS avg_t
                    FROM sports.game_referees g
                    JOIN sports.referee_stats rs
                      ON rs.sport = g.sport
                     AND rs.ref_name IN (g.crew_chief, g.ref_2, g.ref_3)
                     AND rs.games >= 2
                    GROUP BY g.sports_data_id
                ) sub
                WHERE gr.sports_data_id = sub.sports_data_id
                  AND sub.w_opct IS NOT NULL
                """
            )
        conn.commit()
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync Covers NBA/NFL referee O/U stats and game official crews.")
    parser.add_argument("--days-back", type=int, default=0, help="Days back to backfill ESPN official crews (default: 0).")
    parser.add_argument("--days-ahead", type=int, default=1, help="Days ahead to check official crews (default: 1).")
    args = parser.parse_args()
    res = sync_referees_and_assignments(days_back=args.days_back, days_ahead=args.days_ahead)
    print(f"[Covers Referees] Synced {res['ref_stats_upserted']} referee rows, linked {res['games_linked']} games.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
