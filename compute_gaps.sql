-- Function and Trigger to automatically calculate gap, gap_t, and gap_a
-- whenever cash* or tickets* columns are inserted or updated on sports.data

CREATE OR REPLACE FUNCTION update_sports_data_gaps() RETURNS trigger AS $FUNC$
DECLARE
    v_gap integer := 0;
    v_gap_cnt integer := 0;
    v_gap_t integer := 0;
    v_gap_t_cnt integer := 0;
    v_gap_a integer := 0;
    v_gap_a_cnt integer := 0;
BEGIN
    -- SPREAD GAPS (cash - tickets)
    IF NEW.cash IS NOT NULL AND NEW.tickets IS NOT NULL THEN
        v_gap := v_gap + (NEW.cash - NEW.tickets);
        v_gap_cnt := v_gap_cnt + 1;
    END IF;
    IF NEW.cash_pk IS NOT NULL AND NEW.tickets_pk IS NOT NULL THEN
        v_gap := v_gap + (NEW.cash_pk - NEW.tickets_pk);
        v_gap_cnt := v_gap_cnt + 1;
    END IF;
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

    -- TOTAL GAPS (cash_t - tickets_t)
    IF NEW.cash_t IS NOT NULL AND NEW.tickets_t IS NOT NULL THEN
        v_gap_t := v_gap_t + (NEW.cash_t - NEW.tickets_t);
        v_gap_t_cnt := v_gap_t_cnt + 1;
    END IF;
    IF NEW.cash_pk_t IS NOT NULL AND NEW.tickets_pk_t IS NOT NULL THEN
        v_gap_t := v_gap_t + (NEW.cash_pk_t - NEW.tickets_pk_t);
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

    -- MONEYLINE GAPS (cash_ml - tickets_ml)
    IF NEW.cash_a IS NOT NULL AND NEW.tickets_a IS NOT NULL THEN
        v_gap_a := v_gap_a + (NEW.cash_a - NEW.tickets_a);
        v_gap_a_cnt := v_gap_a_cnt + 1;
    END IF;
    IF NEW.cash_pk_ml IS NOT NULL AND NEW.tickets_pk_ml IS NOT NULL THEN
        v_gap_a := v_gap_a + (NEW.cash_pk_ml - NEW.tickets_pk_ml);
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
    IF NEW.cash_pg_ml IS NOT NULL AND NEW.tickets_pg_ml IS NOT NULL THEN
        v_gap_a := v_gap_a + (NEW.cash_pg_ml - NEW.tickets_pg_ml);
        v_gap_a_cnt := v_gap_a_cnt + 1;
    END IF;

    IF v_gap_a_cnt > 0 THEN
        NEW.gap_a := v_gap_a;
    ELSE
        NEW.gap_a := NULL;
    END IF;

    RETURN NEW;
END;
$FUNC$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_update_sports_data_gaps ON sports.data;

CREATE TRIGGER trg_update_sports_data_gaps
BEFORE INSERT OR UPDATE ON sports.data
FOR EACH ROW EXECUTE FUNCTION update_sports_data_gaps();
