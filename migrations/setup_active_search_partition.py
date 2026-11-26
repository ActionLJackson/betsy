#!/usr/bin/env python3
"""
Sets up PostgreSQL fuzzy team search extensions (pg_trgm, unaccent),
canonical Home/Road team city+mascot+abbreviation aliases (sports.team_search_aliases),
and a weekly range-partitioned active search table (sports.active_search_board)
synced live via trigger from sports.data for the rolling ~1-week active window.

Older games outside the active week remain searchable on the Historical Board
(accelerated by pg_trgm GIN indexes on sports.data).
"""
import os
import sys
from datetime import date, timedelta
import psycopg2


PRO_TEAM_DATA = [
    # NFL (32)
    ("NFL", "Arizona Cardinals", ["Cardinals", "Arizona Cardinals", "ARI", "Arizona", "Zona", "Cards"]),
    ("NFL", "Atlanta Falcons", ["Falcons", "Atlanta Falcons", "ATL", "Atlanta", "Dirty Birds"]),
    ("NFL", "Baltimore Ravens", ["Ravens", "Baltimore Ravens", "BAL", "Baltimore"]),
    ("NFL", "Buffalo Bills", ["Bills", "Buffalo Bills", "BUF", "Buffalo"]),
    ("NFL", "Carolina Panthers", ["Panthers", "Carolina Panthers", "CAR", "Carolina"]),
    ("NFL", "Chicago Bears", ["Bears", "Chicago Bears", "CHI", "Chicago"]),
    ("NFL", "Cincinnati Bengals", ["Bengals", "Cincinnati Bengals", "CIN", "Cincinnati", "Cincy"]),
    ("NFL", "Cleveland Browns", ["Browns", "Cleveland Browns", "CLE", "Cleveland"]),
    ("NFL", "Dallas Cowboys", ["Cowboys", "Dallas Cowboys", "DAL", "Dallas"]),
    ("NFL", "Denver Broncos", ["Broncos", "Denver Broncos", "DEN", "Denver"]),
    ("NFL", "Detroit Lions", ["Lions", "Detroit Lions", "DET", "Detroit"]),
    ("NFL", "Green Bay Packers", ["Packers", "Green Bay Packers", "GB", "GNB", "Green Bay"]),
    ("NFL", "Houston Texans", ["Texans", "Houston Texans", "HOU", "Houston"]),
    ("NFL", "Indianapolis Colts", ["Colts", "Indianapolis Colts", "IND", "Indianapolis", "Indy"]),
    ("NFL", "Jacksonville Jaguars", ["Jaguars", "Jacksonville Jaguars", "JAX", "JAC", "Jacksonville", "Jags"]),
    ("NFL", "Kansas City Chiefs", ["Chiefs", "Kansas City Chiefs", "KC", "KAN", "Kansas City"]),
    ("NFL", "Las Vegas Raiders", ["Raiders", "Las Vegas Raiders", "LV", "LVR", "Las Vegas", "Vegas", "Oakland Raiders"]),
    ("NFL", "Los Angeles Chargers", ["Chargers", "Los Angeles Chargers", "LA Chargers", "LAC", "Los Angeles"]),
    ("NFL", "Los Angeles Rams", ["Rams", "Los Angeles Rams", "LA Rams", "LAR", "Los Angeles"]),
    ("NFL", "Miami Dolphins", ["Dolphins", "Miami Dolphins", "MIA", "Miami", "Fins"]),
    ("NFL", "Minnesota Vikings", ["Vikings", "Minnesota Vikings", "MIN", "Minnesota", "Vikes"]),
    ("NFL", "New England Patriots", ["Patriots", "New England Patriots", "NE", "NWE", "New England", "Pats"]),
    ("NFL", "New Orleans Saints", ["Saints", "New Orleans Saints", "NO", "NOR", "New Orleans", "NOLA"]),
    ("NFL", "New York Giants", ["Giants", "New York Giants", "NY Giants", "NYG", "New York"]),
    ("NFL", "New York Jets", ["Jets", "New York Jets", "NY Jets", "NYJ", "New York"]),
    ("NFL", "Philadelphia Eagles", ["Eagles", "Philadelphia Eagles", "PHI", "Philadelphia", "Philly"]),
    ("NFL", "Pittsburgh Steelers", ["Steelers", "Pittsburgh Steelers", "PIT", "Pittsburgh"]),
    ("NFL", "San Francisco 49ers", ["49ers", "San Francisco 49ers", "SF 49ers", "SF", "SFO", "San Francisco", "Niners"]),
    ("NFL", "Seattle Seahawks", ["Seahawks", "Seattle Seahawks", "SEA", "Seattle", "Hawks"]),
    ("NFL", "Tampa Bay Buccaneers", ["Buccaneers", "Tampa Bay Buccaneers", "TB", "TAM", "Tampa Bay", "Tampa", "Bucs"]),
    ("NFL", "Tennessee Titans", ["Titans", "Tennessee Titans", "TEN", "Tennessee"]),
    ("NFL", "Washington Commanders", ["Commanders", "Washington Commanders", "WAS", "WSH", "Washington"]),

    # NBA (30)
    ("NBA", "Atlanta Hawks", ["Hawks", "Atlanta Hawks", "ATL", "Atlanta"]),
    ("NBA", "Boston Celtics", ["Celtics", "Boston Celtics", "BOS", "Boston", "Celts"]),
    ("NBA", "Brooklyn Nets", ["Nets", "Brooklyn Nets", "BKN", "BRK", "Brooklyn"]),
    ("NBA", "Charlotte Hornets", ["Hornets", "Charlotte Hornets", "CHA", "CHO", "Charlotte"]),
    ("NBA", "Chicago Bulls", ["Bulls", "Chicago Bulls", "CHI", "Chicago"]),
    ("NBA", "Cleveland Cavaliers", ["Cavaliers", "Cleveland Cavaliers", "CLE", "Cleveland", "Cavs"]),
    ("NBA", "Dallas Mavericks", ["Mavericks", "Dallas Mavericks", "DAL", "Dallas", "Mavs"]),
    ("NBA", "Denver Nuggets", ["Nuggets", "Denver Nuggets", "DEN", "Denver"]),
    ("NBA", "Detroit Pistons", ["Pistons", "Detroit Pistons", "DET", "Detroit"]),
    ("NBA", "Golden State Warriors", ["Warriors", "Golden State Warriors", "GS", "GSW", "Golden State", "Dubs"]),
    ("NBA", "Houston Rockets", ["Rockets", "Houston Rockets", "HOU", "Houston"]),
    ("NBA", "Indiana Pacers", ["Pacers", "Indiana Pacers", "IND", "Indiana", "Indy"]),
    ("NBA", "Los Angeles Clippers", ["Clippers", "LA Clippers", "Los Angeles Clippers", "LAC", "Los Angeles"]),
    ("NBA", "Los Angeles Lakers", ["Lakers", "LA Lakers", "Los Angeles Lakers", "LAL", "Los Angeles"]),
    ("NBA", "Memphis Grizzlies", ["Grizzlies", "Memphis Grizzlies", "MEM", "Memphis", "Grizz"]),
    ("NBA", "Miami Heat", ["Heat", "Miami Heat", "MIA", "Miami"]),
    ("NBA", "Milwaukee Bucks", ["Bucks", "Milwaukee Bucks", "MIL", "Milwaukee"]),
    ("NBA", "Minnesota Timberwolves", ["Timberwolves", "Minnesota Timberwolves", "MIN", "Minnesota", "Wolves", "TWolves"]),
    ("NBA", "New Orleans Pelicans", ["Pelicans", "New Orleans Pelicans", "NO", "NOP", "New Orleans", "Pels"]),
    ("NBA", "New York Knicks", ["Knicks", "New York Knicks", "NY Knicks", "NYK", "New York"]),
    ("NBA", "Oklahoma City Thunder", ["Thunder", "Oklahoma City Thunder", "OKC", "Oklahoma City"]),
    ("NBA", "Orlando Magic", ["Magic", "Orlando Magic", "ORL", "Orlando"]),
    ("NBA", "Philadelphia 76ers", ["76ers", "Philadelphia 76ers", "PHI", "Philadelphia", "Philly", "Sixers"]),
    ("NBA", "Phoenix Suns", ["Suns", "Phoenix Suns", "PHX", "PHO", "Phoenix"]),
    ("NBA", "Portland Trail Blazers", ["Trailblazers", "Trail Blazers", "Portland Trail Blazers", "POR", "Portland", "Blazers"]),
    ("NBA", "Sacramento Kings", ["Kings", "Sacramento Kings", "SAC", "Sacramento"]),
    ("NBA", "San Antonio Spurs", ["Spurs", "San Antonio Spurs", "SA", "SAS", "San Antonio"]),
    ("NBA", "Toronto Raptors", ["Raptors", "Toronto Raptors", "TOR", "Toronto", "Raps"]),
    ("NBA", "Utah Jazz", ["Jazz", "Utah Jazz", "UTA", "Utah"]),
    ("NBA", "Washington Wizards", ["Wizards", "Washington Wizards", "WAS", "WSH", "Washington"]),

    # NHL (32)
    ("NHL", "Anaheim Ducks", ["Anaheim", "Anaheim Ducks", "Ducks", "ANA"]),
    ("NHL", "Boston Bruins", ["Boston", "Boston Bruins", "Bruins", "BOS"]),
    ("NHL", "Buffalo Sabres", ["Buffalo", "Buffalo Sabres", "Sabres", "BUF"]),
    ("NHL", "Calgary Flames", ["Calgary", "Calgary Flames", "Flames", "CGY", "CAL"]),
    ("NHL", "Carolina Hurricanes", ["Carolina", "Carolina Hurricanes", "Hurricanes", "Canes", "CAR"]),
    ("NHL", "Chicago Blackhawks", ["Chicago", "Chicago Blackhawks", "Blackhawks", "Hawks", "CHI"]),
    ("NHL", "Colorado Avalanche", ["Colorado", "Colorado Avalanche", "Avalanche", "Avs", "COL"]),
    ("NHL", "Columbus Blue Jackets", ["Columbus", "Columbus Blue Jackets", "Blue Jackets", "Jackets", "CBJ"]),
    ("NHL", "Dallas Stars", ["Dallas", "Dallas Stars", "Stars", "DAL"]),
    ("NHL", "Detroit Red Wings", ["Detroit", "Detroit Red Wings", "Red Wings", "Wings", "DET"]),
    ("NHL", "Edmonton Oilers", ["Edmonton", "Edmonton Oilers", "Oilers", "EDM"]),
    ("NHL", "Florida Panthers", ["Florida", "Florida Panthers", "Panthers", "Cats", "FLA"]),
    ("NHL", "Los Angeles Kings", ["Los Angeles", "LA Kings", "Los Angeles Kings", "Kings", "LAK"]),
    ("NHL", "Minnesota Wild", ["Minnesota", "Minnesota Wild", "Wild", "MIN"]),
    ("NHL", "Montreal Canadiens", ["Montreal", "Montreal Canadiens", "Canadiens", "Habs", "MTL", "MON"]),
    ("NHL", "Nashville Predators", ["Nashville", "Nashville Predators", "Predators", "Preds", "NSH", "NAS"]),
    ("NHL", "New Jersey Devils", ["New Jersey", "New Jersey Devils", "Devils", "NJ", "NJD"]),
    ("NHL", "New York Islanders", ["NY Islanders", "New York Islanders", "Islanders", "Isles", "NYI"]),
    ("NHL", "New York Rangers", ["NY Rangers", "New York Rangers", "Rangers", "NYR"]),
    ("NHL", "Ottawa Senators", ["Ottawa", "Ottawa Senators", "Senators", "Sens", "OTT"]),
    ("NHL", "Philadelphia Flyers", ["Philadelphia", "Philadelphia Flyers", "Flyers", "Philly", "PHI"]),
    ("NHL", "Pittsburgh Penguins", ["Pittsburgh", "Pittsburgh Penguins", "Penguins", "Pens", "PIT"]),
    ("NHL", "San Jose Sharks", ["San Jose", "San Jose Sharks", "Sharks", "SJ", "SJS"]),
    ("NHL", "Seattle Kraken", ["Seattle", "Seattle Kraken", "Kraken", "SEA"]),
    ("NHL", "St. Louis Blues", ["St. Louis", "St Louis", "St. Louis Blues", "Saint Louis Blues", "Blues", "STL"]),
    ("NHL", "Tampa Bay Lightning", ["Tampa Bay", "Tampa", "Tampa Bay Lightning", "Lightning", "Bolts", "TB", "TBL"]),
    ("NHL", "Toronto Maple Leafs", ["Toronto", "Toronto Maple Leafs", "Maple Leafs", "Leafs", "TOR"]),
    ("NHL", "Utah Hockey Club", ["Utah", "Utah Hockey Club", "Utah Mammoth", "Mammoth", "UTA"]),
    ("NHL", "Vancouver Canucks", ["Vancouver", "Vancouver Canucks", "Canucks", "Nucks", "VAN"]),
    ("NHL", "Vegas Golden Knights", ["Vegas", "Las Vegas", "Vegas Golden Knights", "Golden Knights", "Knights", "VGK"]),
    ("NHL", "Washington Capitals", ["Washington", "Washington Capitals", "Capitals", "Caps", "WAS", "WSH"]),
    ("NHL", "Winnipeg Jets", ["Winnipeg", "Winnipeg Jets", "Jets", "WPG"]),

    # MLB (30)
    ("MLB", "Arizona Diamondbacks", ["ARI", "Diamondbacks", "Arizona Diamondbacks", "DBacks", "Arizona"]),
    ("MLB", "Atlanta Braves", ["ATL", "Braves", "Atlanta Braves", "Atlanta"]),
    ("MLB", "Baltimore Orioles", ["BAL", "Orioles", "Baltimore Orioles", "Baltimore", "Os"]),
    ("MLB", "Boston Red Sox", ["BOS", "Red Sox", "Boston Red Sox", "Boston", "Sox"]),
    ("MLB", "Chicago Cubs", ["CHC", "CUB", "Cubs", "Chicago Cubs", "Chicago"]),
    ("MLB", "Chicago White Sox", ["CWS", "CHW", "White Sox", "Chicago White Sox", "Chicago"]),
    ("MLB", "Cincinnati Reds", ["CIN", "Reds", "Cincinnati Reds", "Cincinnati", "Cincy"]),
    ("MLB", "Cleveland Guardians", ["CLE", "Guardians", "Cleveland Guardians", "Cleveland"]),
    ("MLB", "Colorado Rockies", ["COL", "Rockies", "Colorado Rockies", "Colorado"]),
    ("MLB", "Detroit Tigers", ["DET", "Tigers", "Detroit Tigers", "Detroit"]),
    ("MLB", "Houston Astros", ["HOU", "Astros", "Houston Astros", "Houston", "Stros"]),
    ("MLB", "Kansas City Royals", ["KC", "KAN", "Royals", "Kansas City Royals", "Kansas City"]),
    ("MLB", "Los Angeles Angels", ["LAA", "Angels", "Los Angeles Angels", "LA Angels", "Anaheim Angels"]),
    ("MLB", "Los Angeles Dodgers", ["LAD", "Dodgers", "Los Angeles Dodgers", "LA Dodgers"]),
    ("MLB", "Miami Marlins", ["MIA", "Marlins", "Miami Marlins", "Miami"]),
    ("MLB", "Milwaukee Brewers", ["MIL", "Brewers", "Milwaukee Brewers", "Milwaukee", "Crew"]),
    ("MLB", "Minnesota Twins", ["MIN", "Twins", "Minnesota Twins", "Minnesota"]),
    ("MLB", "New York Mets", ["NYM", "Mets", "New York Mets", "NY Mets"]),
    ("MLB", "New York Yankees", ["NYY", "Yankees", "New York Yankees", "NY Yankees", "Yanks"]),
    ("MLB", "Athletics", ["OAK", "ATH", "Athletics", "Oakland Athletics", "Sacramento Athletics", "As"]),
    ("MLB", "Philadelphia Phillies", ["PHI", "Phillies", "Philadelphia Phillies", "Philadelphia", "Philly", "Phils"]),
    ("MLB", "Pittsburgh Pirates", ["PIT", "Pirates", "Pittsburgh Pirates", "Pittsburgh", "Bucs"]),
    ("MLB", "San Diego Padres", ["SD", "SDG", "Padres", "San Diego Padres", "San Diego"]),
    ("MLB", "San Francisco Giants", ["SF", "SFO", "Giants", "San Francisco Giants", "SF Giants", "San Francisco"]),
    ("MLB", "Seattle Mariners", ["SEA", "Mariners", "Seattle Mariners", "Seattle", "Ms"]),
    ("MLB", "St. Louis Cardinals", ["STL", "Cardinals", "St. Louis Cardinals", "Saint Louis Cardinals", "St. Louis"]),
    ("MLB", "Tampa Bay Rays", ["TB", "TAM", "Rays", "Tampa Bay Rays", "Tampa Bay", "Tampa"]),
    ("MLB", "Texas Rangers", ["TEX", "Rangers", "Texas Rangers", "Texas"]),
    ("MLB", "Toronto Blue Jays", ["TOR", "Blue Jays", "Toronto Blue Jays", "Toronto", "Jays"]),
    ("MLB", "Washington Nationals", ["WAS", "WSH", "Nationals", "Washington Nationals", "Washington", "Nats"]),

    # WNBA
    ("WNBA", "Atlanta Dream", ["Atlanta", "Dream", "ATL Dream", "Atlanta Dream", "ATL"]),
    ("WNBA", "Chicago Sky", ["Chicago", "Sky", "Chicago Sky", "CHI"]),
    ("WNBA", "Connecticut Sun", ["Connecticut", "Sun", "Connecticut Sun", "CON"]),
    ("WNBA", "Dallas Wings", ["Dallas", "Wings", "Dallas Wings", "DAL"]),
    ("WNBA", "Golden State Valkyries", ["Golden State", "Valkyries", "GS Valkyries", "Golden State Valkyries", "GSV"]),
    ("WNBA", "Indiana Fever", ["Indiana", "Fever", "Indiana Fever", "IND"]),
    ("WNBA", "Las Vegas Aces", ["Las Vegas", "Vegas", "Aces", "Las Vegas Aces", "LVA"]),
    ("WNBA", "Los Angeles Sparks", ["Los Angeles", "Sparks", "LA Sparks", "Los Angeles Sparks", "LAS"]),
    ("WNBA", "Minnesota Lynx", ["Minnesota", "Lynx", "Minnesota Lynx", "MIN"]),
    ("WNBA", "New York Liberty", ["New York", "Liberty", "NY Liberty", "New York Liberty", "NYL"]),
    ("WNBA", "Phoenix Mercury", ["Phoenix", "Mercury", "Phoenix Mercury", "PHX"]),
    ("WNBA", "Seattle Storm", ["Seattle", "Storm", "Seattle Storm", "SEA"]),
    ("WNBA", "Washington Mystics", ["Washington", "Mystics", "Washington Mystics", "WAS"]),
]


def get_dsn():
    return os.environ.get(
        "SPORTS_DB_DSN",
        "dbname='sports' user='postgres' host='localhost' port='5432'",
    )


def run_setup():
    conn = psycopg2.connect(get_dsn())
    conn.autocommit = True
    cur = conn.cursor()

    print("[1/5] Ensuring extensions pg_trgm and unaccent...")
    cur.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")
    cur.execute("CREATE EXTENSION IF NOT EXISTS unaccent;")

    print("[2/5] Creating normalization helper & sports.team_search_aliases...")
    cur.execute("""
        CREATE OR REPLACE FUNCTION sports.normalize_search_str(txt TEXT)
        RETURNS TEXT
        LANGUAGE sql
        IMMUTABLE
        AS $$
            SELECT regexp_replace(
                lower(public.unaccent(COALESCE(txt, ''))),
                '[^a-z0-9\\s]+',
                ' ',
                'g'
            );
        $$;
    """)

    cur.execute("""
        CREATE OR REPLACE FUNCTION sports.sport_priority_rank(sp TEXT)
        RETURNS SMALLINT
        LANGUAGE sql
        IMMUTABLE
        AS $$
            SELECT CASE UPPER(TRIM(COALESCE(sp, '')))
                WHEN 'NFL'  THEN 1::smallint
                WHEN 'CFB'  THEN 2::smallint
                WHEN 'NBA'  THEN 3::smallint
                WHEN 'CBB'  THEN 4::smallint
                WHEN 'NHL'  THEN 5::smallint
                WHEN 'MLB'  THEN 6::smallint
                WHEN 'WNBA' THEN 7::smallint
                WHEN 'UFC'  THEN 8::smallint
                WHEN 'CFL'  THEN 9::smallint
                WHEN 'TEN'  THEN 15::smallint
                WHEN 'SOC'  THEN 20::smallint
                ELSE 25::smallint
            END;
        $$;
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS sports.team_search_aliases (
            sport          TEXT NOT NULL,
            team_key       TEXT NOT NULL,
            full_display   TEXT NOT NULL,
            search_aliases TEXT NOT NULL,
            PRIMARY KEY (sport, team_key)
        );
    """)

    # Seed canonical pro team aliases for every board variant
    alias_rows = {}
    for sport, full_display, variants in PRO_TEAM_DATA:
        all_tokens_str = " ".join(dict.fromkeys([full_display] + variants))
        norm_aliases = " ".join(all_tokens_str.lower().replace(".", "").split())
        for v in set([full_display] + variants):
            k = v.strip().lower()
            if k:
                alias_rows[(sport.upper(), k)] = (sport.upper(), k, full_display, norm_aliases)

    # Fold in sports.team_translations (CFB, CBB, SOC, TEN, UFC, etc.)
    cur.execute("""
        SELECT
            UPPER(TRIM(COALESCE(sport, ''))),
            TRIM(translated_name),
            STRING_AGG(DISTINCT raw_name, ' ')
        FROM sports.team_translations
        WHERE translated_name IS NOT NULL AND TRIM(translated_name) != ''
        GROUP BY 1, 2;
    """)
    for sp, trans_name, raw_concat in cur.fetchall():
        if not sp or not trans_name:
            continue
        t_key = trans_name.lower()
        combined = f"{trans_name} {raw_concat or ''}".lower().replace(".", " ")
        # Expand common college St / State variations
        if " st" in f" {combined} ":
            combined += " state"
        if (sp, t_key) in alias_rows:
            existing = alias_rows[(sp, t_key)]
            merged = f"{existing[3]} {combined}"
            alias_rows[(sp, t_key)] = (sp, t_key, existing[2], merged)
        else:
            # Pick longest human-readable variant as display if translated_name is short
            alias_rows[(sp, t_key)] = (sp, t_key, trans_name, combined)

    cur.executemany(
        """
        INSERT INTO sports.team_search_aliases (sport, team_key, full_display, search_aliases)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (sport, team_key) DO UPDATE
        SET full_display = EXCLUDED.full_display,
            search_aliases = EXCLUDED.search_aliases;
        """,
        list(alias_rows.values()),
    )
    print(f"    -> Upserted {len(alias_rows)} team search alias mappings.")

    print("[3/5] Creating weekly range-partitioned table sports.active_search_board...")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sports.active_search_board (
            game_id         INTEGER NOT NULL,
            game_date       TIMESTAMP WITHOUT TIME ZONE NOT NULL,
            sport           TEXT NOT NULL,
            sport_rank      SMALLINT NOT NULL DEFAULT 25,
            rot             INTEGER,
            status          TEXT,
            is_final        BOOLEAN DEFAULT FALSE,
            away_team       TEXT NOT NULL,
            home_team       TEXT NOT NULL,
            away_display    TEXT NOT NULL,
            home_display    TEXT NOT NULL,
            away_search     TEXT NOT NULL,
            home_search     TEXT NOT NULL,
            combined_search TEXT NOT NULL,
            PRIMARY KEY (game_id, game_date)
        ) PARTITION BY RANGE (game_date);
    """)

    # Create weekly partitions covering [today - 7 days, today + 21 days] + default safety partition,
    # and drop weekly partitions older than 14 days so the partitioned table stays tiny (~1-2 weeks)!
    cur.execute("""
        CREATE OR REPLACE FUNCTION sports.ensure_active_search_partitions()
        RETURNS void
        LANGUAGE plpgsql
        AS $$
        DECLARE
            base_monday DATE := date_trunc('week', CURRENT_DATE)::date;
            wk_start    DATE;
            wk_end      DATE;
            part_name   TEXT;
            rec         RECORD;
        BEGIN
            FOR i IN -1..3 LOOP
                wk_start := base_monday + (i * 7);
                wk_end   := wk_start + 7;
                part_name := format('active_search_board_%s', to_char(wk_start, 'YYYY_MM_DD'));
                IF to_regclass('sports.' || part_name) IS NULL THEN
                    EXECUTE format(
                        'CREATE TABLE sports.%I PARTITION OF sports.active_search_board FOR VALUES FROM (%L) TO (%L);',
                        part_name,
                        wk_start::timestamp,
                        wk_end::timestamp
                    );
                END IF;
            END LOOP;

            IF to_regclass('sports.active_search_board_default') IS NULL THEN
                EXECUTE 'CREATE TABLE sports.active_search_board_default PARTITION OF sports.active_search_board DEFAULT;';
            END IF;

            -- Prune old weekly partitions older than 14 days
            FOR rec IN
                SELECT c.relname AS child_name
                FROM pg_inherits i
                JOIN pg_class c ON c.oid = i.inhrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE i.inhparent = 'sports.active_search_board'::regclass
                  AND n.nspname = 'sports'
                  AND c.relname ~ '^active_search_board_[0-9]{4}_[0-9]{2}_[0-9]{2}$'
            LOOP
                wk_start := to_date(substring(rec.child_name FROM '([0-9]{4}_[0-9]{2}_[0-9]{2})$'), 'YYYY_MM_DD');
                IF (wk_start + 7) < (CURRENT_DATE - 10) THEN
                    EXECUTE format('DROP TABLE IF EXISTS sports.%I;', rec.child_name);
                END IF;
            END LOOP;

            -- Keep default partition clean of stale rows outside the active 10-day window
            DELETE FROM sports.active_search_board
            WHERE game_date < (CURRENT_DATE - INTERVAL '3 days')
               OR game_date >= (CURRENT_DATE + INTERVAL '14 days');
        END;
        $$;
    """)
    cur.execute("SELECT sports.ensure_active_search_partitions();")

    print("[4/5] Creating pg_trgm GIN indexes on active_search_board and sports.data...")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_asb_away_trgm ON sports.active_search_board USING gin (away_search gin_trgm_ops);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_asb_home_trgm ON sports.active_search_board USING gin (home_search gin_trgm_ops);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_asb_combined_trgm ON sports.active_search_board USING gin (combined_search gin_trgm_ops);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_asb_date_rank ON sports.active_search_board (game_date ASC, sport_rank ASC);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_asb_game_id ON sports.active_search_board (game_id);")

    # Trigram indexes on sports.data for fast Historical Board team search
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sports_data_away_trgm ON sports.data USING gin (lower(away_team) gin_trgm_ops);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_sports_data_home_trgm ON sports.data USING gin (lower(home_team) gin_trgm_ops);")

    print("[5/5] Installing live sync trigger on sports.data & populating active week...")
    cur.execute("""
        CREATE OR REPLACE FUNCTION sports.sync_active_search_board_fn()
        RETURNS TRIGGER
        LANGUAGE plpgsql
        AS $$
        DECLARE
            v_sport      TEXT;
            v_away_disp  TEXT;
            v_home_disp  TEXT;
            v_away_al    TEXT;
            v_home_al    TEXT;
            v_away_srch  TEXT;
            v_home_srch  TEXT;
        BEGIN
            IF TG_OP = 'DELETE' THEN
                DELETE FROM sports.active_search_board WHERE game_id = OLD.id;
                RETURN OLD;
            END IF;

            -- If game_date changed on UPDATE (e.g. 00:00:00 placeholder resolved to kickoff time), remove old partition entry
            IF TG_OP = 'UPDATE' AND OLD.date IS DISTINCT FROM NEW.date THEN
                DELETE FROM sports.active_search_board WHERE game_id = OLD.id AND game_date = OLD.date;
            END IF;

            -- Only index games inside the active ~2-week window; everything else belongs to Historical Board
            IF NEW.date IS NULL
               OR NEW.away_team IS NULL
               OR NEW.home_team IS NULL
               OR NEW.date < (CURRENT_DATE - INTERVAL '3 days')
               OR NEW.date >= (CURRENT_DATE + INTERVAL '14 days') THEN
                DELETE FROM sports.active_search_board WHERE game_id = NEW.id;
                RETURN NEW;
            END IF;

            v_sport := UPPER(TRIM(COALESCE(NEW.sport, '')));

            SELECT full_display, search_aliases
              INTO v_away_disp, v_away_al
              FROM sports.team_search_aliases
             WHERE sport = v_sport AND team_key = LOWER(TRIM(NEW.away_team))
             LIMIT 1;

            SELECT full_display, search_aliases
              INTO v_home_disp, v_home_al
              FROM sports.team_search_aliases
             WHERE sport = v_sport AND team_key = LOWER(TRIM(NEW.home_team))
             LIMIT 1;

            v_away_disp := COALESCE(v_away_disp, NEW.away_team);
            v_home_disp := COALESCE(v_home_disp, NEW.home_team);
            v_away_srch := sports.normalize_search_str(NEW.away_team || ' ' || COALESCE(v_away_al, ''));
            v_home_srch := sports.normalize_search_str(NEW.home_team || ' ' || COALESCE(v_home_al, ''));

            INSERT INTO sports.active_search_board (
                game_id, game_date, sport, sport_rank, rot, status, is_final,
                away_team, home_team, away_display, home_display,
                away_search, home_search, combined_search
            ) VALUES (
                NEW.id,
                NEW.date,
                v_sport,
                sports.sport_priority_rank(v_sport),
                NEW.rot,
                NEW.status,
                COALESCE(NEW.is_final, FALSE),
                NEW.away_team,
                NEW.home_team,
                v_away_disp,
                v_home_disp,
                v_away_srch,
                v_home_srch,
                sports.normalize_search_str(v_sport || ' ' || v_away_srch || ' ' || v_home_srch || ' ' || COALESCE(NEW.rot::text, ''))
            )
            ON CONFLICT (game_id, game_date) DO UPDATE SET
                sport           = EXCLUDED.sport,
                sport_rank      = EXCLUDED.sport_rank,
                rot             = EXCLUDED.rot,
                status          = EXCLUDED.status,
                is_final        = EXCLUDED.is_final,
                away_team       = EXCLUDED.away_team,
                home_team       = EXCLUDED.home_team,
                away_display    = EXCLUDED.away_display,
                home_display    = EXCLUDED.home_display,
                away_search     = EXCLUDED.away_search,
                home_search     = EXCLUDED.home_search,
                combined_search = EXCLUDED.combined_search;

            RETURN NEW;
        END;
        $$;
    """)

    cur.execute("DROP TRIGGER IF EXISTS trg_sync_active_search_board ON sports.data;")
    cur.execute("""
        CREATE TRIGGER trg_sync_active_search_board
        AFTER INSERT OR UPDATE OF date, sport, away_team, home_team, rot, status, is_final OR DELETE
        ON sports.data
        FOR EACH ROW
        EXECUTE FUNCTION sports.sync_active_search_board_fn();
    """)
    cur.execute("SELECT EXISTS (SELECT 1 FROM pg_subscription WHERE subenabled = TRUE);")
    is_logical_sub = bool((cur.fetchone() or [False])[0])
    if is_logical_sub:
        # Subscriber receives active_search_board rows via betsy_data_sub; disable local trigger to prevent conflict=insert_exists
        cur.execute("ALTER TABLE sports.data DISABLE TRIGGER trg_sync_active_search_board;")
        conn.commit()
        print("✅ Configured active_search_board schema on logical subscriber (trigger disabled; data arrives via replication).")
        conn.close()
        return

    cur.execute("ALTER TABLE sports.data ENABLE ALWAYS TRIGGER trg_sync_active_search_board;")

    # Populate / refresh all active-window games right now
    cur.execute("TRUNCATE TABLE sports.active_search_board;")
    cur.execute("""
        INSERT INTO sports.active_search_board (
            game_id, game_date, sport, sport_rank, rot, status, is_final,
            away_team, home_team, away_display, home_display,
            away_search, home_search, combined_search
        )
        SELECT
            d.id,
            d.date,
            UPPER(TRIM(COALESCE(d.sport, ''))),
            sports.sport_priority_rank(d.sport),
            d.rot,
            d.status,
            COALESCE(d.is_final, FALSE),
            d.away_team,
            d.home_team,
            COALESCE(aa.full_display, d.away_team),
            COALESCE(ha.full_display, d.home_team),
            sports.normalize_search_str(d.away_team || ' ' || COALESCE(aa.search_aliases, '')),
            sports.normalize_search_str(d.home_team || ' ' || COALESCE(ha.search_aliases, '')),
            sports.normalize_search_str(
                UPPER(TRIM(COALESCE(d.sport, ''))) || ' ' ||
                d.away_team || ' ' || COALESCE(aa.search_aliases, '') || ' ' ||
                d.home_team || ' ' || COALESCE(ha.search_aliases, '') || ' ' ||
                COALESCE(d.rot::text, '')
            )
        FROM sports.data d
        LEFT JOIN sports.team_search_aliases aa
               ON aa.sport = UPPER(TRIM(COALESCE(d.sport, '')))
              AND aa.team_key = LOWER(TRIM(d.away_team))
        LEFT JOIN sports.team_search_aliases ha
               ON ha.sport = UPPER(TRIM(COALESCE(d.sport, '')))
              AND ha.team_key = LOWER(TRIM(d.home_team))
        WHERE d.date >= (CURRENT_DATE - INTERVAL '3 days')
          AND d.date <  (CURRENT_DATE + INTERVAL '14 days')
          AND d.away_team IS NOT NULL
          AND d.home_team IS NOT NULL
        ON CONFLICT (game_id, game_date) DO NOTHING;
    """)

    cur.execute("ANALYZE sports.active_search_board;")
    cur.execute("SELECT count(*) FROM sports.active_search_board;")
    total_active = cur.fetchone()[0]

    cur.execute("""
        SELECT c.relname, pg_total_relation_size(c.oid)
        FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid
        WHERE i.inhparent = 'sports.active_search_board'::regclass
        ORDER BY c.relname;
    """)
    parts = cur.fetchall()
    print(f"Done! Populated {total_active} active-window games across {len(parts)} weekly partitions:")
    for pname, sz in parts:
        print(f"  - {pname} ({sz // 1024} KB)")

    cur.close()
    conn.close()


if __name__ == "__main__":
    run_setup()
