"""Shared PostgreSQL writes for DraftKings/VSiN betting-split monitors."""

import datetime as dt


DK_LINE_SCHEMA_STATEMENTS = (
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_spread_dk double precision",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_total_dk double precision",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_moneyline_dk double precision",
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


UPSERT_DK_GAME_SQL = """
WITH candidate AS (
    SELECT existing.id
    FROM sports.data AS existing
    WHERE (%(dk_id)s IS NOT NULL AND existing.dk_id = %(dk_id)s)
       OR (
            existing.date::date = %(game_date)s::date
        AND existing.away_team = %(away_team)s
        AND existing.home_team = %(home_team)s
       )
    ORDER BY
        CASE WHEN %(dk_id)s IS NOT NULL AND existing.dk_id = %(dk_id)s THEN 0 ELSE 1 END,
        CASE WHEN existing.date::time != '00:00:00' THEN 0 ELSE 1 END,
        existing.id ASC
    LIMIT 1
), updated AS (
    UPDATE sports.data AS target
    SET tickets_dk = %(tickets_spread)s,
        tickets_dk_t = %(tickets_total)s,
        tickets_dk_ml = %(tickets_moneyline)s,
        cash_dk = %(cash_spread)s,
        cash_dk_t = %(cash_total)s,
        cash_dk_ml = %(cash_moneyline)s,
        line_spread_dk = %(line_spread)s,
        line_total_dk = %(line_total)s,
        line_moneyline_dk = %(line_moneyline)s,
        dk_id = COALESCE(%(dk_id)s, target.dk_id),
        sport = COALESCE(NULLIF(target.sport, ''), %(sport)s)
    FROM candidate
    WHERE target.id = candidate.id
    RETURNING target.id
), inserted AS (
    INSERT INTO sports.data (
        tickets_dk, tickets_dk_t, tickets_dk_ml,
        cash_dk, cash_dk_t, cash_dk_ml,
        line_spread_dk, line_total_dk, line_moneyline_dk,
        dk_id, sport, date, away_team, home_team
    )
    SELECT
        %(tickets_spread)s, %(tickets_total)s, %(tickets_moneyline)s,
        %(cash_spread)s, %(cash_total)s, %(cash_moneyline)s,
        %(line_spread)s, %(line_total)s, %(line_moneyline)s,
        %(dk_id)s, %(sport)s, %(game_date)s, %(away_team)s, %(home_team)s
    WHERE NOT EXISTS (SELECT 1 FROM updated)
    ON CONFLICT (home_team, away_team, date) DO UPDATE SET
        tickets_dk = EXCLUDED.tickets_dk,
        tickets_dk_t = EXCLUDED.tickets_dk_t,
        tickets_dk_ml = EXCLUDED.tickets_dk_ml,
        cash_dk = EXCLUDED.cash_dk,
        cash_dk_t = EXCLUDED.cash_dk_t,
        cash_dk_ml = EXCLUDED.cash_dk_ml,
        line_spread_dk = EXCLUDED.line_spread_dk,
        line_total_dk = EXCLUDED.line_total_dk,
        line_moneyline_dk = EXCLUDED.line_moneyline_dk,
        dk_id = COALESCE(EXCLUDED.dk_id, sports.data.dk_id),
        sport = COALESCE(NULLIF(sports.data.sport, ''), EXCLUDED.sport)
    RETURNING id
)
SELECT id, 'updated' AS operation FROM updated
UNION ALL
SELECT id, 'inserted' AS operation FROM inserted
LIMIT 1
"""


def ensure_dk_line_columns(cursor):
    for statement in DK_LINE_SCHEMA_STATEMENTS:
        cursor.execute(statement)


def ensure_sbd_split_columns(cursor):
    for statement in SBD_SPLIT_SCHEMA_STATEMENTS:
        cursor.execute(statement)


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
    cursor.execute(UPSERT_DK_GAME_SQL, values)
    return cursor.fetchone()
