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

ACTION_SCHEMA_STATEMENTS = (
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS action_id text",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_a integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_a integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS gap_a integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_a_ml integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_a_ml integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_a_t integer",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_a_t integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS action_id text",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS tickets_a integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS cash_a integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS gap_a integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS tickets_a_ml integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS cash_a_ml integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS tickets_a_t integer",
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS cash_a_t integer",
    "CREATE INDEX IF NOT EXISTS idx_sports_data_action_id ON sports.data (action_id) WHERE action_id IS NOT NULL",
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
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS is_neutral_site boolean DEFAULT false",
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
    "ALTER TABLE sports.tennis ADD COLUMN IF NOT EXISTS is_neutral_site boolean DEFAULT false",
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


def _unfrozen_split_col_sql(col_name: str, incoming_expr: str, alias: str = "target") -> str:
    prefix = f"{alias}." if alias else ""
    return f"COALESCE({incoming_expr}, {prefix}{col_name})"


_DK_TARGET_NEW_DATE = "%(game_date)s"
_DK_CONFLICT_KO = _unfrozen_split_col_sql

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
    SET tickets_dk = COALESCE(%(tickets_spread)s, target.tickets_dk),
        tickets_dk_t = COALESCE(%(tickets_total)s, target.tickets_dk_t),
        tickets_dk_ml = COALESCE(%(tickets_moneyline)s, target.tickets_dk_ml),
        cash_dk = COALESCE(%(cash_spread)s, target.cash_dk),
        cash_dk_t = COALESCE(%(cash_total)s, target.cash_dk_t),
        cash_dk_ml = COALESCE(%(cash_moneyline)s, target.cash_dk_ml),
        line_spread_dk = COALESCE(%(line_spread)s, target.line_spread_dk),
        line_total_dk = COALESCE(%(line_total)s, target.line_total_dk),
        line_moneyline_dk = COALESCE(%(line_moneyline)s, target.line_moneyline_dk),
        close_spread_pk = COALESCE(target.close_spread_pk, %(line_spread)s),
        close_total_pk = COALESCE(target.close_total_pk, %(line_total)s),
        close_ml_pk = COALESCE(target.close_ml_pk, %(line_moneyline)s),
        dk_id = COALESCE(%(dk_id)s, target.dk_id),
        is_neutral_site = CASE WHEN %(mark_neutral_site)s IS TRUE THEN TRUE ELSE COALESCE(target.is_neutral_site, FALSE) END,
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
    SET tickets_dk = COALESCE(%(tickets_spread)s, target.tickets_dk),
        tickets_dk_t = COALESCE(%(tickets_total)s, target.tickets_dk_t),
        tickets_dk_ml = COALESCE(%(tickets_moneyline)s, target.tickets_dk_ml),
        cash_dk = COALESCE(%(cash_spread)s, target.cash_dk),
        cash_dk_t = COALESCE(%(cash_total)s, target.cash_dk_t),
        cash_dk_ml = COALESCE(%(cash_moneyline)s, target.cash_dk_ml),
        line_spread_dk = COALESCE(%(line_spread)s, target.line_spread_dk),
        line_total_dk = COALESCE(%(line_total)s, target.line_total_dk),
        line_moneyline_dk = COALESCE(%(line_moneyline)s, target.line_moneyline_dk),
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
        dk_id, sport, date, away_team, home_team, is_neutral_site
    )
    SELECT
        %(tickets_spread)s, %(tickets_total)s, %(tickets_moneyline)s,
        %(cash_spread)s, %(cash_total)s, %(cash_moneyline)s,
        %(line_spread)s, %(line_total)s, %(line_moneyline)s,
        %(line_spread)s, %(line_total)s, %(line_moneyline)s,
        %(dk_id)s, %(sport)s, %(game_date)s, %(away_team)s, %(home_team)s, COALESCE(%(mark_neutral_site)s, FALSE)
    WHERE NOT EXISTS (SELECT 1 FROM updated)
      AND NOT EXISTS (SELECT 1 FROM updated_tennis)
    ON CONFLICT (home_team, away_team, date) DO UPDATE SET
        tickets_dk = COALESCE(EXCLUDED.tickets_dk, sports.data.tickets_dk),
        tickets_dk_t = COALESCE(EXCLUDED.tickets_dk_t, sports.data.tickets_dk_t),
        tickets_dk_ml = COALESCE(EXCLUDED.tickets_dk_ml, sports.data.tickets_dk_ml),
        cash_dk = COALESCE(EXCLUDED.cash_dk, sports.data.cash_dk),
        cash_dk_t = COALESCE(EXCLUDED.cash_dk_t, sports.data.cash_dk_t),
        cash_dk_ml = COALESCE(EXCLUDED.cash_dk_ml, sports.data.cash_dk_ml),
        line_spread_dk = COALESCE(EXCLUDED.line_spread_dk, sports.data.line_spread_dk),
        line_total_dk = COALESCE(EXCLUDED.line_total_dk, sports.data.line_total_dk),
        line_moneyline_dk = COALESCE(EXCLUDED.line_moneyline_dk, sports.data.line_moneyline_dk),
        close_spread_pk = COALESCE(sports.data.close_spread_pk, EXCLUDED.line_spread_dk),
        close_total_pk = COALESCE(sports.data.close_total_pk, EXCLUDED.line_total_dk),
        close_ml_pk = COALESCE(sports.data.close_ml_pk, EXCLUDED.line_moneyline_dk),
        dk_id = COALESCE(EXCLUDED.dk_id, sports.data.dk_id),
        is_neutral_site = COALESCE(sports.data.is_neutral_site, FALSE) OR COALESCE(EXCLUDED.is_neutral_site, FALSE),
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


def ensure_action_columns(cursor):
    cursor.execute("""
        SELECT count(*) FROM information_schema.columns
        WHERE table_schema = 'sports' AND table_name = 'data'
          AND column_name IN ('action_id', 'tickets_a', 'cash_a', 'gap_a', 'tickets_a_ml', 'cash_a_ml', 'tickets_a_t', 'cash_a_t')
    """)
    row = cursor.fetchone()
    if not row or row[0] < 8:
        for statement in ACTION_SCHEMA_STATEMENTS:
            cursor.execute(statement)


def ensure_covers_columns(cursor):
    cursor.execute("""
        SELECT count(*) FROM information_schema.columns 
        WHERE table_schema = 'sports' AND table_name = 'data'
          AND column_name IN ('covers_id', 'tickets_covers', 'top10_covers', 'trending_to', 'live_clock', 'away_logo_url', 'home_logo_url', 'is_neutral_site')
    """)
    row = cursor.fetchone()
    if not row or row[0] < 8:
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

    values.setdefault('mark_neutral_site', bool(values.get('is_neutral_site', False)))

    def _orient_dk_values_to_inverted_row(vals: dict, db_away: str, db_home: str) -> dict:
        oriented = dict(vals)
        oriented['away_team'] = db_away
        oriented['home_team'] = db_home
        oriented['away_aliases'] = [db_away]
        oriented['home_aliases'] = [db_home]
        if sport not in ('TEN', 'TENNIS', 'UFC', 'MMA', 'BOX', 'BOXING'):
            oriented['mark_neutral_site'] = True
        for k_pct in ('tickets_spread', 'cash_spread', 'tickets_moneyline', 'cash_moneyline'):
            if oriented.get(k_pct) is not None:
                oriented[k_pct] = 100 - int(oriented[k_pct])
        if oriented.get('line_spread') is not None:
            oriented['line_spread'] = -float(oriented['line_spread'])
        if oriented.get('line_moneyline') is not None:
            ml_v = float(oriented['line_moneyline'])
            oriented['line_moneyline'] = -ml_v if abs(ml_v) <= 105 else None
        return oriented

    # Bidirectional Covers <-> DK deduplication & orientation guard (both pre-link and post-link!)
    dk_id_val = values.get('dk_id')
    gdate_raw = values.get('game_date')
    if sport and sport not in ('TEN', 'TENNIS') and values.get('away_team') and values.get('home_team') and gdate_raw:
        already_linked = False
        if dk_id_val:
            cursor.execute(
                "SELECT id, away_team, home_team FROM sports.data WHERE dk_id = %s ORDER BY id ASC LIMIT 1",
                (dk_id_val,),
            )
            linked_row = cursor.fetchone()
            if linked_row:
                already_linked = True
                db_a = (linked_row[1] or '').strip()
                db_h = (linked_row[2] or '').strip()
                away_als_up = {str(x).upper() for x in (values.get('away_aliases') or []) if x}
                home_als_up = {str(x).upper() for x in (values.get('home_aliases') or []) if x}
                is_linked_inv = False
                if db_a.upper() in home_als_up and db_h.upper() in away_als_up and not (db_a.upper() in away_als_up and db_h.upper() in home_als_up):
                    is_linked_inv = True
                else:
                    try:
                        from matchup_dedup_ai import canonicalize_school_or_team
                        in_a_k = canonicalize_school_or_team(str(values['away_team']), sport)
                        in_h_k = canonicalize_school_or_team(str(values['home_team']), sport)
                        db_a_k = canonicalize_school_or_team(db_a, sport)
                        db_h_k = canonicalize_school_or_team(db_h, sport)
                        if (in_a_k & db_h_k) and (in_h_k & db_a_k) and not ((in_a_k & db_a_k) and (in_h_k & db_h_k)):
                            is_linked_inv = True
                    except Exception:
                        pass
                if is_linked_inv:
                    values = _orient_dk_values_to_inverted_row(values, db_a, db_h)
        if not already_linked:
            try:
                from matchup_dedup_ai import find_existing_matchup_interchangeable
                if isinstance(gdate_raw, dt.datetime):
                    gd_obj = gdate_raw.date()
                elif isinstance(gdate_raw, dt.date):
                    gd_obj = gdate_raw
                else:
                    gd_obj = dt.date.fromisoformat(str(gdate_raw)[:10])
                ex_row, is_inv = find_existing_matchup_interchangeable(
                    cursor,
                    sport=sport,
                    game_date=gd_obj,
                    away_team=str(values['away_team']),
                    home_team=str(values['home_team']),
                    missing_col="dk_id",
                    allow_ai=True,
                )
                if ex_row:
                    if not is_inv:
                        if ex_row['away_team'] not in values['away_aliases']:
                            values['away_aliases'] = list(values['away_aliases']) + [ex_row['away_team']]
                        if ex_row['home_team'] not in values['home_aliases']:
                            values['home_aliases'] = list(values['home_aliases']) + [ex_row['home_team']]
                    else:
                        # Orient incoming DK splits to existing neutral-site row's away/home order
                        values = _orient_dk_values_to_inverted_row(values, ex_row['away_team'], ex_row['home_team'])
            except Exception as dedup_exc:
                print(f"[dk_splits_db] Dedup check note: {dedup_exc}")

    cursor.execute(UPSERT_DK_GAME_SQL, values)
    return cursor.fetchone()

