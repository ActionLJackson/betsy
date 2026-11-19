import datetime as dt
import os
from pathlib import Path
import re
import sys

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

try:
    from mlb_team_map import normalize_mlb_team, mlb_team_aliases
except ImportError:
    normalize_mlb_team = None
    mlb_team_aliases = None

try:
    from nhl_team_map import normalize_nhl_team, nhl_team_aliases
except ImportError:
    normalize_nhl_team = None
    nhl_team_aliases = None


DK_LINE_SCHEMA_STATEMENTS = (
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_spread_dk double precision",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_total_dk double precision",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_moneyline_dk double precision",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS circa_id text",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS circa_id text",
)

SBD_SPLIT_SCHEMA_STATEMENTS = (
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS sbd_id text",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_sbd numeric",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_sbd numeric",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_sbd_t numeric",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_sbd_t numeric",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_sbd_ml numeric",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_sbd_ml numeric",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS modified_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP",
)

PP_SPLIT_SCHEMA_STATEMENTS = (
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_pp integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_pp integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_pp_t integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_pp_t integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_pp_ml integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_pp_ml integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS cash_pp integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS tickets_pp integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS cash_pp_t integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS tickets_pp_t integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS cash_pp_ml integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS tickets_pp_ml integer",
)

COVERS_SCHEMA_STATEMENTS = (
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS covers_id text",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS covers_contest_id text",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS covers_matchup_url text",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_covers integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_covers_t integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_covers_ml integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS top10_covers integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS top10_covers_t integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS top10_covers_ml integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS picks_covers integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS picks_covers_t integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS picks_covers_ml integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS top10_picks_covers integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS top10_picks_covers_t integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS top10_picks_covers_ml integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS live_clock text",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS trending_total double precision",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS trending_to text",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS covers_cover_by text",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS away_logo_url text",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS home_logo_url text",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS covers_id text",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS covers_contest_id text",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS covers_matchup_url text",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS tickets_covers integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS tickets_covers_t integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS tickets_covers_ml integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS top10_covers integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS top10_covers_t integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS top10_covers_ml integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS picks_covers integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS picks_covers_t integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS picks_covers_ml integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS top10_picks_covers integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS top10_picks_covers_t integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS top10_picks_covers_ml integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS live_clock text",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS trending_total double precision",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS trending_to text",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS covers_cover_by text",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS away_logo_url text",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS home_logo_url text",
    """CREATE TABLE IF NOT EXISTS sports.team_logos (
        id SERIAL PRIMARY KEY,
        sport TEXT NOT NULL,
        team_name TEXT NOT NULL,
        covers_abbr TEXT,
        static_url TEXT NOT NULL,
        source_url TEXT,
        updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (sport, team_name)
    )""",
)


from kickoff_cutoff import freeze_split_col_sql

_DK_TARGET_NEW_DATE = "%(game_date)s"
_DK_CONFLICT_KO = freeze_split_col_sql

UPSERT_DK_GAME_SQL = f"""
WITH candidate AS (
    SELECT existing.id
    FROM sports.data AS existing
    WHERE (
        %(dk_id)s IS NOT NULL
        AND existing.dk_id = %(dk_id)s
        AND (
            existing.date::date = %(game_date)s::date
            OR existing.date::date BETWEEN %(game_date)s::date - 1 AND %(game_date)s::date + 1
            OR (UPPER(COALESCE(%(sport)s, existing.sport, '')) IN ('UFC', 'MMA') AND existing.date::date BETWEEN %(game_date)s::date - 2 AND %(game_date)s::date + 2)
        )
    )
       OR (
            existing.date::date = %(game_date)s::date
        AND (
            (existing.away_team = %(away_team)s AND existing.home_team = %(home_team)s)
            OR (
                (existing.away_team = ANY(%(away_aliases)s) OR %(away_team)s = ANY(ARRAY[existing.away_team]))
                AND
                (existing.home_team = ANY(%(home_aliases)s) OR %(home_team)s = ANY(ARRAY[existing.home_team]))
            )
            OR (
                REGEXP_REPLACE(REGEXP_REPLACE(REGEXP_REPLACE(UPPER(existing.away_team), '\\yST\\y', 'STATE', 'g'), '^E\\y', 'EASTERN', 'g'), '[^A-Z0-9]', '', 'g')
                = REGEXP_REPLACE(REGEXP_REPLACE(REGEXP_REPLACE(UPPER(%(away_team)s), '\\yST\\y', 'STATE', 'g'), '^E\\y', 'EASTERN', 'g'), '[^A-Z0-9]', '', 'g')
                AND
                REGEXP_REPLACE(REGEXP_REPLACE(REGEXP_REPLACE(UPPER(existing.home_team), '\\yST\\y', 'STATE', 'g'), '^E\\y', 'EASTERN', 'g'), '[^A-Z0-9]', '', 'g')
                = REGEXP_REPLACE(REGEXP_REPLACE(REGEXP_REPLACE(UPPER(%(home_team)s), '\\yST\\y', 'STATE', 'g'), '^E\\y', 'EASTERN', 'g'), '[^A-Z0-9]', '', 'g')
            )
        )
       )
    ORDER BY
        CASE WHEN %(dk_id)s IS NOT NULL AND existing.dk_id = %(dk_id)s THEN 0 ELSE 1 END,
        CASE WHEN existing.date::time != '00:00:00' THEN 0 ELSE 1 END,
        existing.id ASC
    LIMIT 1
), updated AS (
    UPDATE sports.data AS target
    SET tickets_dk = {freeze_split_col_sql("tickets_dk", "%(tickets_spread)s", alias="target")},
        tickets_dk_t = {freeze_split_col_sql("tickets_dk_t", "%(tickets_total)s", alias="target")},
        tickets_dk_ml = {freeze_split_col_sql("tickets_dk_ml", "%(tickets_moneyline)s", alias="target")},
        cash_dk = {freeze_split_col_sql("cash_dk", "%(cash_spread)s", alias="target")},
        cash_dk_t = {freeze_split_col_sql("cash_dk_t", "%(cash_total)s", alias="target")},
        cash_dk_ml = {freeze_split_col_sql("cash_dk_ml", "%(cash_moneyline)s", alias="target")},
        line_spread_dk = {freeze_split_col_sql("line_spread_dk", "%(line_spread)s", alias="target")},
        line_total_dk = {freeze_split_col_sql("line_total_dk", "%(line_total)s", alias="target")},
        line_moneyline_dk = {freeze_split_col_sql("line_moneyline_dk", "%(line_moneyline)s", alias="target")},
        close_spread_pk = COALESCE(target.close_spread_pk, %(line_spread)s),
        close_total_pk = COALESCE(target.close_total_pk, %(line_total)s),
        close_ml_pk = COALESCE(target.close_ml_pk, %(line_moneyline)s),
        dk_id = COALESCE(%(dk_id)s, target.dk_id),
        sport = CASE WHEN UPPER(COALESCE(target.sport, '')) IN ('', 'EURO', 'EUROLEAGUE') AND UPPER(COALESCE(%(sport)s, '')) = 'EUR' THEN 'EUR' ELSE COALESCE(NULLIF(target.sport, ''), %(sport)s) END,
        away_team = CASE WHEN UPPER(COALESCE(%(sport)s, target.sport, '')) IN ('MLB', 'NHL') THEN %(away_team)s ELSE target.away_team END,
        home_team = CASE WHEN UPPER(COALESCE(%(sport)s, target.sport, '')) IN ('MLB', 'NHL') THEN %(home_team)s ELSE target.home_team END
    FROM candidate
    WHERE target.id = candidate.id
    RETURNING target.id
), candidate_tennis AS (
    SELECT t.id
    FROM sports.tennis AS t
    WHERE NOT EXISTS (SELECT 1 FROM updated)
      AND UPPER(COALESCE(%(sport)s, '')) IN ('TEN', 'TENNIS')
      AND (
          (
              %(dk_id)s IS NOT NULL AND %(dk_id)s != '' AND %(dk_id)s != 'n/a'
              AND t.dk_id = %(dk_id)s
              AND (t.date::date = %(game_date)s::date OR abs(t.date::date - %(game_date)s::date) <= 1)
          )
          OR (
              (t.date::date = %(game_date)s::date OR abs(t.date::date - %(game_date)s::date) <= 1)
              AND (
                  (t.away_team = %(away_team)s AND t.home_team = %(home_team)s)
                  OR (t.away_team = %(home_team)s AND t.home_team = %(away_team)s)
                  OR (
                      REPLACE(LOWER(t.away_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', '')
                      AND REPLACE(LOWER(t.home_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', '')
                  )
                  OR (
                      REPLACE(LOWER(t.away_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', '')
                      AND REPLACE(LOWER(t.home_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', '')
                  )
              )
          )
      )
    ORDER BY
        CASE WHEN %(dk_id)s IS NOT NULL AND t.dk_id = %(dk_id)s THEN 0 ELSE 1 END,
        CASE WHEN (t.away_team = %(away_team)s AND t.home_team = %(home_team)s) THEN 0 ELSE 1 END,
        t.id ASC
    LIMIT 1
), updated_tennis AS (
    UPDATE sports.tennis AS target
    SET tickets_dk = {freeze_split_col_sql("tickets_dk", "%(tickets_spread)s", alias="target")},
        tickets_dk_t = {freeze_split_col_sql("tickets_dk_t", "%(tickets_total)s", alias="target")},
        tickets_dk_ml = {freeze_split_col_sql("tickets_dk_ml", "%(tickets_moneyline)s", alias="target")},
        cash_dk = {freeze_split_col_sql("cash_dk", "%(cash_spread)s", alias="target")},
        cash_dk_t = {freeze_split_col_sql("cash_dk_t", "%(cash_total)s", alias="target")},
        cash_dk_ml = {freeze_split_col_sql("cash_dk_ml", "%(cash_moneyline)s", alias="target")},
        line_spread_dk = {freeze_split_col_sql("line_spread_dk", "%(line_spread)s", alias="target")},
        line_total_dk = {freeze_split_col_sql("line_total_dk", "%(line_total)s", alias="target")},
        line_moneyline_dk = {freeze_split_col_sql("line_moneyline_dk", "%(line_moneyline)s", alias="target")},
        close_spread_pk = COALESCE(target.close_spread_pk, %(line_spread)s),
        close_total_pk = COALESCE(target.close_total_pk, %(line_total)s),
        close_ml_pk = COALESCE(target.close_ml_pk, %(line_moneyline)s),
        dk_id = COALESCE(%(dk_id)s, target.dk_id),
        modified_at = CURRENT_TIMESTAMP
    FROM candidate_tennis
    WHERE target.id = candidate_tennis.id
    RETURNING target.id
), inserted AS (
    INSERT INTO sports.data (
        tickets_dk, tickets_dk_t, tickets_dk_ml,
        cash_dk, cash_dk_t, cash_dk_ml,
        line_spread_dk, line_total_dk, line_moneyline_dk,
        close_spread_pk, close_total_pk, close_ml_pk,
        dk_id, sport, date, away_team, home_team
    )
    SELECT
        %(tickets_spread)s, %(tickets_total)s, %(tickets_moneyline)s,
        %(cash_spread)s, %(cash_total)s, %(cash_moneyline)s,
        %(line_spread)s, %(line_total)s, %(line_moneyline)s,
        %(line_spread)s, %(line_total)s, %(line_moneyline)s,
        %(dk_id)s, %(sport)s, %(game_date)s, %(away_team)s, %(home_team)s
    WHERE NOT EXISTS (SELECT 1 FROM updated)
      AND NOT EXISTS (SELECT 1 FROM updated_tennis)
    ON CONFLICT (home_team, away_team, date) DO UPDATE SET
        tickets_dk = {freeze_split_col_sql("tickets_dk", "EXCLUDED.tickets_dk", alias="sports.data")},
        tickets_dk_t = {freeze_split_col_sql("tickets_dk_t", "EXCLUDED.tickets_dk_t", alias="sports.data")},
        tickets_dk_ml = {freeze_split_col_sql("tickets_dk_ml", "EXCLUDED.tickets_dk_ml", alias="sports.data")},
        cash_dk = {freeze_split_col_sql("cash_dk", "EXCLUDED.cash_dk", alias="sports.data")},
        cash_dk_t = {freeze_split_col_sql("cash_dk_t", "EXCLUDED.cash_dk_t", alias="sports.data")},
        cash_dk_ml = {freeze_split_col_sql("cash_dk_ml", "EXCLUDED.cash_dk_ml", alias="sports.data")},
        line_spread_dk = {freeze_split_col_sql("line_spread_dk", "EXCLUDED.line_spread_dk", alias="sports.data")},
        line_total_dk = {freeze_split_col_sql("line_total_dk", "EXCLUDED.line_total_dk", alias="sports.data")},
        line_moneyline_dk = {freeze_split_col_sql("line_moneyline_dk", "EXCLUDED.line_moneyline_dk", alias="sports.data")},
        close_spread_pk = COALESCE(sports.data.close_spread_pk, EXCLUDED.line_spread_dk),
        close_total_pk = COALESCE(sports.data.close_total_pk, EXCLUDED.line_total_dk),
        close_ml_pk = COALESCE(sports.data.close_ml_pk, EXCLUDED.line_moneyline_dk),
        dk_id = COALESCE(EXCLUDED.dk_id, sports.data.dk_id),
        sport = COALESCE(NULLIF(sports.data.sport, ''), EXCLUDED.sport)
    RETURNING id
)
SELECT id, 'updated' AS operation FROM updated
UNION ALL
SELECT id, 'archived_tennis_updated' AS operation FROM updated_tennis
UNION ALL
SELECT id, 'inserted' AS operation FROM inserted
LIMIT 1
"""


def parse_line(text):
    if not text:
        return None
    cleaned = text.replace('\u2212', '-').replace(',', '').replace('\xa0', '').strip().upper()
    if cleaned in {'', '-', 'N/A', 'NONE'}:
        return None
    if cleaned in {'PK', 'PICK', 'PICKEM', "PICK'EM", 'EVEN'}:
        return 0.0
    match = re.search(r'[+-]?\d+(?:\.\d+)?', cleaned)
    return float(match.group(0)) if match else None


def extract_dk_home_lines(away_data, home_data):
    """
    Extracts HOME-team oriented spread, total, and moneyline from VSiN DK split table cells.
    VSiN table structure:
      away_data: [rot, away_team, spread, spread_handle, spread_bets, total, total_handle, total_bets, ml, ml_handle, ml_bets]
      home_data: [rot, home_team, spread, spread_handle, spread_bets, total, total_handle, total_bets, ml, ml_handle, ml_bets]
    Returns: (line_spread, line_total, line_moneyline)
    """
    # 1. Spread (Home team line)
    line_spread = parse_line(home_data[2].text) if home_data and len(home_data) > 2 else None
    if line_spread is None and away_data and len(away_data) > 2:
        away_sp = parse_line(away_data[2].text)
        if away_sp is not None:
            line_spread = -away_sp

    # 2. Total (Game total line)
    line_total = parse_line(home_data[5].text) if home_data and len(home_data) > 5 else None
    if line_total is None and away_data and len(away_data) > 5:
        line_total = parse_line(away_data[5].text)

    # 3. Moneyline (Home team line)
    line_moneyline = parse_line(home_data[8].text) if home_data and len(home_data) > 8 else None
    if line_moneyline is None and away_data and len(away_data) > 8:
        away_ml = parse_line(away_data[8].text)
        if away_ml is not None:
            if abs(away_ml) <= 105:
                line_moneyline = -away_ml
            elif away_ml > 0:
                line_moneyline = - (away_ml + 20)
            else:
                line_moneyline = abs(away_ml) - 20 if abs(away_ml) > 120 else -away_ml

    return line_spread, line_total, line_moneyline


def ensure_dk_line_columns(cursor):
    cursor.execute("""
        SELECT count(*) FROM information_schema.columns 
        WHERE table_schema = 'sports' AND table_name = 'data'
          AND column_name IN ('line_spread_dk', 'circa_id')
    """)
    row = cursor.fetchone()
    if not row or row[0] < 2:
        for statement in DK_LINE_SCHEMA_STATEMENTS:
            cursor.execute(statement)


def ensure_sbd_split_columns(cursor):
    cursor.execute("""
        SELECT 1 FROM information_schema.columns 
        WHERE table_schema = 'sports' AND table_name = 'data' AND column_name = 'tickets_sbd'
        LIMIT 1
    """)
    if not cursor.fetchone():
        for statement in SBD_SPLIT_SCHEMA_STATEMENTS:
            cursor.execute(statement)


def ensure_pp_split_columns(cursor):
    cursor.execute("""
        SELECT 1 FROM information_schema.columns 
        WHERE table_schema = 'sports' AND table_name = 'data' AND column_name = 'tickets_pp'
        LIMIT 1
    """)
    if not cursor.fetchone():
        for statement in PP_SPLIT_SCHEMA_STATEMENTS:
            cursor.execute(statement)


def ensure_covers_columns(cursor):
    cursor.execute("""
        SELECT count(*) FROM information_schema.columns 
        WHERE table_schema = 'sports' AND table_name = 'data'
          AND column_name IN ('covers_id', 'tickets_covers', 'top10_covers', 'trending_to', 'live_clock', 'away_logo_url', 'home_logo_url')
    """)
    row = cursor.fetchone()
    if not row or row[0] < 7:
        for statement in COVERS_SCHEMA_STATEMENTS:
            cursor.execute(statement)


def _expand_db_team_aliases(cursor, sport: str, team_name: str) -> list[str]:
    if not team_name:
        return []
    aliases = {team_name}
    st_v1 = re.sub(r"\bST\b", "State", team_name)
    st_v2 = re.sub(r"\bState\b", "ST", team_name, flags=re.IGNORECASE)
    aliases.update([st_v1, st_v2])
    try:
        cursor.execute(
            """
            SELECT raw_name, translated_name
            FROM sports.team_translations
            WHERE (UPPER(sport) = UPPER(%s) OR UPPER(sport) LIKE UPPER(%s) || '%%')
              AND (UPPER(raw_name) = ANY(%s) OR UPPER(translated_name) = ANY(%s))
            """,
            (
                sport or "",
                (sport or "")[:3],
                [a.upper() for a in aliases if a],
                [a.upper() for a in aliases if a],
            ),
        )
        for r_name, t_name in cursor.fetchall():
            if r_name:
                aliases.add(r_name.strip())
            if t_name:
                aliases.add(t_name.strip())
    except Exception:
        pass
    return sorted(a for a in aliases if a)


def parse_vsin_section_date(header_cell, now=None):
    """Parse VSiN's abbreviated section date and handle year boundaries."""
    now = now or dt.datetime.now()
    short_date = header_cell.find("span", class_="sp-short") if header_cell else None
    if not short_date:
        return now

    clean_text = short_date.get_text(strip=True)
    if "," in clean_text:
        clean_text = clean_text.split(",")[-1].strip()

    parsed = None
    for fmt in ("%b %d", "%B %d"):
        try:
            parsed = dt.datetime.strptime(clean_text, fmt).replace(year=now.year)
            break
        except ValueError:
            continue

    if not parsed:
        return now

    if parsed.date() < (now.date() - dt.timedelta(days=180)):
        parsed = parsed.replace(year=now.year + 1)
    elif parsed.date() > (now.date() + dt.timedelta(days=180)):
        parsed = parsed.replace(year=now.year - 1)
    return parsed


def upsert_dk_game(cursor, **values):
    """Update by stable DK ID/date matchup, or insert a newly discovered game."""
    sport = (values.get('sport') or '').upper()
    if sport in ('MLB', 'BASEBALL'):
        if normalize_mlb_team and mlb_team_aliases:
            a_norm = normalize_mlb_team(values.get('away_team'))
            h_norm = normalize_mlb_team(values.get('home_team'))
            values['away_team'] = a_norm
            values['home_team'] = h_norm
            values['away_aliases'] = mlb_team_aliases(a_norm)
            values['home_aliases'] = mlb_team_aliases(h_norm)
        else:
            values.setdefault('away_aliases', [values.get('away_team')])
            values.setdefault('home_aliases', [values.get('home_team')])
    elif sport in ('NHL', 'HOCKEY'):
        if normalize_nhl_team and nhl_team_aliases:
            a_norm = normalize_nhl_team(values.get('away_team'))
            h_norm = normalize_nhl_team(values.get('home_team'))
            values['away_team'] = a_norm
            values['home_team'] = h_norm
            values['away_aliases'] = nhl_team_aliases(a_norm)
            values['home_aliases'] = nhl_team_aliases(h_norm)
        else:
            values.setdefault('away_aliases', [values.get('away_team')])
            values.setdefault('home_aliases', [values.get('home_team')])
    else:
        values.setdefault(
            'away_aliases',
            _expand_db_team_aliases(cursor, sport, values.get('away_team')) or [values.get('away_team')],
        )
        values.setdefault(
            'home_aliases',
            _expand_db_team_aliases(cursor, sport, values.get('home_team')) or [values.get('home_team')],
        )

    cursor.execute(UPSERT_DK_GAME_SQL, values)
    return cursor.fetchone()

