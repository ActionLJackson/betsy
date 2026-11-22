-- migrations/sync_pikkit_to_pregame.sql
-- Restores automatic PostgreSQL synchronization from Pikkit columns (*_pk)
-- onto the original Pregame columns (tickets, cash, tickets_t, cash_t,
-- tickets_pg_ml, cash_pg_ml, wager_sum, raw_tix_sum, close, close_t, total, close_ml)
-- WITHOUT EVER overwriting historical data from prior years/weeks.
--
-- Orientation verified against 2017-2023 Pregame.com & DraftKings/Circa rows:
--   * Spread (tickets, cash) & ML (tickets_pg_ml, cash_pg_ml): AWAY % -> 100 - tickets_pk*, 100 - cash_pk*
--   * Total (tickets_t, cash_t): OVER % -> tickets_pk_t, cash_pk_t

CREATE OR REPLACE FUNCTION public.sync_pikkit_to_pregame_columns()
RETURNS trigger
LANGUAGE plpgsql
AS $FUNC$
DECLARE
    v_now_et timestamp without time zone := (NOW() AT TIME ZONE 'America/New_York');
    v_is_active_window boolean;
BEGIN
    v_is_active_window := (
        NEW.date IS NOT NULL
        AND NEW.date >= (v_now_et - INTERVAL '7 days')
    );

    IF v_is_active_window THEN
        -- Active / upcoming window (last 7 days + future): keep pregame columns synced
        -- with Pikkit (which is already frozen at T+15m by kickoff_cutoff.py).
        IF NEW.tickets_pk IS NOT NULL THEN
            NEW.tickets := 100 - NEW.tickets_pk;
        END IF;
        IF NEW.cash_pk IS NOT NULL THEN
            NEW.cash := 100 - NEW.cash_pk;
        END IF;

        IF NEW.tickets_pk_ml IS NOT NULL THEN
            NEW.tickets_pg_ml := 100 - NEW.tickets_pk_ml;
        END IF;
        IF NEW.cash_pk_ml IS NOT NULL THEN
            NEW.cash_pg_ml := 100 - NEW.cash_pk_ml;
        END IF;

        IF NEW.tickets_pk_t IS NOT NULL THEN
            NEW.tickets_t := NEW.tickets_pk_t;
        END IF;
        IF NEW.cash_pk_t IS NOT NULL THEN
            NEW.cash_t := NEW.cash_pk_t;
        END IF;

        IF NEW.total_wagered_pk IS NOT NULL THEN
            NEW.wager_sum := ROUND(NEW.total_wagered_pk)::integer;
        END IF;
        IF NEW.num_bets_pk IS NOT NULL THEN
            NEW.raw_tix_sum := NEW.num_bets_pk;
        END IF;
    ELSE
        -- Historical rows (>7 days old, including all 2017-2025 Pregame.com archives):
        -- STRICT NON-OVERWRITE: only populate when the legacy column IS NULL.
        IF NEW.tickets IS NULL AND NEW.tickets_pk IS NOT NULL THEN
            NEW.tickets := 100 - NEW.tickets_pk;
        END IF;
        IF NEW.cash IS NULL AND NEW.cash_pk IS NOT NULL THEN
            NEW.cash := 100 - NEW.cash_pk;
        END IF;

        IF NEW.tickets_pg_ml IS NULL AND NEW.tickets_pk_ml IS NOT NULL THEN
            NEW.tickets_pg_ml := 100 - NEW.tickets_pk_ml;
        END IF;
        IF NEW.cash_pg_ml IS NULL AND NEW.cash_pk_ml IS NOT NULL THEN
            NEW.cash_pg_ml := 100 - NEW.cash_pk_ml;
        END IF;

        IF NEW.tickets_t IS NULL AND NEW.tickets_pk_t IS NOT NULL THEN
            NEW.tickets_t := NEW.tickets_pk_t;
        END IF;
        IF NEW.cash_t IS NULL AND NEW.cash_pk_t IS NOT NULL THEN
            NEW.cash_t := NEW.cash_pk_t;
        END IF;

        IF NEW.wager_sum IS NULL AND NEW.total_wagered_pk IS NOT NULL THEN
            NEW.wager_sum := ROUND(NEW.total_wagered_pk)::integer;
        END IF;
        IF NEW.raw_tix_sum IS NULL AND NEW.num_bets_pk IS NOT NULL THEN
            NEW.raw_tix_sum := NEW.num_bets_pk;
        END IF;
    END IF;

    -- Closing line fallbacks (never overwrite existing non-null legacy lines)
    IF NEW.close IS NULL AND NEW.close_spread_pk IS NOT NULL AND NEW.close_spread_pk <> 0 THEN
        NEW.close := NEW.close_spread_pk;
    END IF;
    IF NEW.close_t IS NULL AND NEW.close_total_pk IS NOT NULL AND NEW.close_total_pk <> 0 THEN
        NEW.close_t := NEW.close_total_pk;
    END IF;
    IF NEW.total IS NULL AND NEW.close_total_pk IS NOT NULL AND NEW.close_total_pk <> 0 THEN
        NEW.total := NEW.close_total_pk;
    END IF;
    IF NEW.close_ml IS NULL AND NEW.close_ml_pk IS NOT NULL AND NEW.close_ml_pk <> 0 THEN
        NEW.close_ml := NEW.close_ml_pk;
    END IF;

    RETURN NEW;
END;
$FUNC$;

DROP TRIGGER IF EXISTS trg_01_sync_pikkit_to_pregame ON sports.data;

CREATE TRIGGER trg_01_sync_pikkit_to_pregame
BEFORE INSERT OR UPDATE ON sports.data
FOR EACH ROW
EXECUTE FUNCTION public.sync_pikkit_to_pregame_columns();

-- Prevent double-counting Pikkit + synced legacy columns inside update_sports_data_gaps()
CREATE OR REPLACE FUNCTION public.update_sports_data_gaps()
RETURNS trigger
LANGUAGE plpgsql
AS $FUNC$
DECLARE
    v_gap integer := 0;
    v_gap_cnt integer := 0;
    v_gap_t integer := 0;
    v_gap_t_cnt integer := 0;
    v_gap_a integer := 0;
    v_gap_a_cnt integer := 0;
BEGIN
    -- SPREAD GAPS (cash - tickets)
    IF NEW.cash_dk IS NOT NULL AND NEW.tickets_dk IS NOT NULL THEN
        v_gap := v_gap + (NEW.cash_dk - NEW.tickets_dk);
        v_gap_cnt := v_gap_cnt + 1;
    END IF;
    IF NEW.cash_circa IS NOT NULL AND NEW.tickets_circa IS NOT NULL THEN
        v_gap := v_gap + (NEW.cash_circa - NEW.tickets_circa);
        v_gap_cnt := v_gap_cnt + 1;
    END IF;
    IF NEW.cash_sbd IS NOT NULL AND NEW.tickets_sbd IS NOT NULL THEN
        v_gap := v_gap + (NEW.cash_sbd - NEW.tickets_sbd);
        v_gap_cnt := v_gap_cnt + 1;
    END IF;
    IF NEW.cash_bk IS NOT NULL AND NEW.tickets_bk IS NOT NULL THEN
        v_gap := v_gap + (NEW.cash_bk - NEW.tickets_bk);
        v_gap_cnt := v_gap_cnt + 1;
    END IF;

    IF v_gap_cnt > 0 THEN
        NEW.gap := v_gap;
    ELSE
        NEW.gap := NULL;
    END IF;

    -- TOTAL GAPS (cash_t - tickets_t): prefer Pikkit if present, else legacy cash_t/tickets_t
    IF NEW.cash_pk_t IS NOT NULL AND NEW.tickets_pk_t IS NOT NULL THEN
        v_gap_t := v_gap_t + (NEW.cash_pk_t - NEW.tickets_pk_t);
        v_gap_t_cnt := v_gap_t_cnt + 1;
    ELSIF NEW.cash_t IS NOT NULL AND NEW.tickets_t IS NOT NULL THEN
        v_gap_t := v_gap_t + (NEW.cash_t - NEW.tickets_t);
        v_gap_t_cnt := v_gap_t_cnt + 1;
    END IF;
    IF NEW.cash_dk_t IS NOT NULL AND NEW.tickets_dk_t IS NOT NULL THEN
        v_gap_t := v_gap_t + (NEW.cash_dk_t - NEW.tickets_dk_t);
        v_gap_t_cnt := v_gap_t_cnt + 1;
    END IF;
    IF NEW.cash_circa_t IS NOT NULL AND NEW.tickets_circa_t IS NOT NULL THEN
        v_gap_t := v_gap_t + (NEW.cash_circa_t - NEW.tickets_circa_t);
        v_gap_t_cnt := v_gap_t_cnt + 1;
    END IF;
    IF NEW.cash_sbd_t IS NOT NULL AND NEW.tickets_sbd_t IS NOT NULL THEN
        v_gap_t := v_gap_t + (NEW.cash_sbd_t - NEW.tickets_sbd_t);
        v_gap_t_cnt := v_gap_t_cnt + 1;
    END IF;
    IF NEW.cash_bk_t IS NOT NULL AND NEW.tickets_bk_t IS NOT NULL THEN
        v_gap_t := v_gap_t + (NEW.cash_bk_t - NEW.tickets_bk_t);
        v_gap_t_cnt := v_gap_t_cnt + 1;
    END IF;

    IF v_gap_t_cnt > 0 THEN
        NEW.gap_t := v_gap_t;
    ELSE
        NEW.gap_t := NULL;
    END IF;

    -- MONEYLINE GAPS: prefer Pikkit if present, else legacy cash_pg_ml/tickets_pg_ml
    IF NEW.cash_pk_ml IS NOT NULL AND NEW.tickets_pk_ml IS NOT NULL THEN
        v_gap_a := v_gap_a + (NEW.cash_pk_ml - NEW.tickets_pk_ml);
        v_gap_a_cnt := v_gap_a_cnt + 1;
    ELSIF NEW.cash_pg_ml IS NOT NULL AND NEW.tickets_pg_ml IS NOT NULL THEN
        v_gap_a := v_gap_a + (NEW.cash_pg_ml - NEW.tickets_pg_ml);
        v_gap_a_cnt := v_gap_a_cnt + 1;
    END IF;
    IF NEW.cash_dk_ml IS NOT NULL AND NEW.tickets_dk_ml IS NOT NULL THEN
        v_gap_a := v_gap_a + (NEW.cash_dk_ml - NEW.tickets_dk_ml);
        v_gap_a_cnt := v_gap_a_cnt + 1;
    END IF;
    IF NEW.cash_circa_ml IS NOT NULL AND NEW.tickets_circa_ml IS NOT NULL THEN
        v_gap_a := v_gap_a + (NEW.cash_circa_ml - NEW.tickets_circa_ml);
        v_gap_a_cnt := v_gap_a_cnt + 1;
    END IF;
    IF NEW.cash_sbd_ml IS NOT NULL AND NEW.tickets_sbd_ml IS NOT NULL THEN
        v_gap_a := v_gap_a + (NEW.cash_sbd_ml - NEW.tickets_sbd_ml);
        v_gap_a_cnt := v_gap_a_cnt + 1;
    END IF;
    IF NEW.cash_bk_ml IS NOT NULL AND NEW.tickets_bk_ml IS NOT NULL THEN
        v_gap_a := v_gap_a + (NEW.cash_bk_ml - NEW.tickets_bk_ml);
        v_gap_a_cnt := v_gap_a_cnt + 1;
    END IF;

    IF v_gap_a_cnt > 0 THEN
        NEW.gap_a := v_gap_a;
    ELSE
        NEW.gap_a := NULL;
    END IF;

    RETURN NEW;
END;
$FUNC$;

-- Keep main_view (/betsy/sides/) and main_view_total (/betsy/total/) Eastern-Time aware
-- and resilient when Circa/DK is NULL on a row.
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
  AND left(sport, 3) = ANY (ARRAY['MLB'::text, 'NBA'::text, 'NHL'::text, 'UFL'::text, 'CFB'::text, 'NFL'::text, 'CBB'::text, 'XFB'::text])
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
  AND left(sport, 3) = ANY (ARRAY['MLB'::text, 'NBA'::text, 'NHL'::text, 'UFL'::text, 'CFB'::text, 'NFL'::text, 'CBB'::text, 'XFB'::text])
ORDER BY diff_all_t DESC NULLS LAST;
