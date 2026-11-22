ALTER DATABASE sports SET TIMEZONE TO 'America/New_York';

CREATE OR REPLACE VIEW public.main_view AS
SELECT
    id,
    date::date AS date,
    away_team,
    home_team,
    COALESCE(line_spread_dk, close_spread_pk, close) AS line,
    cash,
    tickets,
    tickets - cash AS diff,
    cash_dk,
    tickets_dk,
    tickets_dk - cash_dk AS diff_dk,
    cash_circa,
    tickets_circa,
    tickets_circa - cash_circa AS diff_circa,
    wager_sum,
    wager_sum_ml,
    CASE
        WHEN (tickets IS NOT NULL AND cash IS NOT NULL)
          OR (tickets_dk IS NOT NULL AND cash_dk IS NOT NULL)
          OR (tickets_circa IS NOT NULL AND cash_circa IS NOT NULL)
        THEN (COALESCE(tickets - cash, 0) + COALESCE(tickets_dk - cash_dk, 0))::numeric
             + COALESCE(tickets_circa - cash_circa, 0)
        ELSE NULL
    END AS diff_all
FROM sports.data
WHERE date::date = (NOW() AT TIME ZONE 'America/New_York')::date
  AND left(sport, 3) IN ('MLB','NBA','NHL','UFL','CFB','NFL','CBB','XFB')
ORDER BY diff_all DESC NULLS LAST;

CREATE OR REPLACE VIEW public.main_view_total AS
SELECT
    id,
    date::date AS date,
    away_team,
    home_team,
    COALESCE(line_total_dk, close_total_pk, close_t, total) AS line,
    cash_t,
    tickets_t,
    tickets_t - cash_t AS diff_t,
    cash_dk_t,
    tickets_dk_t,
    tickets_dk_t - cash_dk_t AS diff_dk_t,
    cash_circa_t,
    tickets_circa_t,
    tickets_circa_t - cash_circa_t AS diff_circa_t,
    ou_cash,
    CASE
        WHEN (tickets_t IS NOT NULL AND cash_t IS NOT NULL)
          OR (tickets_dk_t IS NOT NULL AND cash_dk_t IS NOT NULL)
          OR (tickets_circa_t IS NOT NULL AND cash_circa_t IS NOT NULL)
        THEN (COALESCE(tickets_t - cash_t, 0) + COALESCE(tickets_dk_t - cash_dk_t, 0))::numeric
             + COALESCE(tickets_circa_t - cash_circa_t, 0)
        ELSE NULL
    END AS diff_all_t
FROM sports.data
WHERE date::date = (NOW() AT TIME ZONE 'America/New_York')::date
  AND left(sport, 3) IN ('MLB','NBA','NHL','UFL','CFB','NFL','CBB','XFB')
ORDER BY diff_all_t DESC NULLS LAST;

CREATE OR REPLACE VIEW public.tennis_view AS
SELECT
    id,
    date::date AS date,
    away_team,
    home_team,
    cash,
    tickets,
    tickets - cash AS diff
FROM sports.data
WHERE date::date = (NOW() AT TIME ZONE 'America/New_York')::date
  AND sport = 'dk-ten'
ORDER BY diff DESC;
