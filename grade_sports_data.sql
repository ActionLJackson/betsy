-- Ensure columns exist
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cover_ml integer;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS home_score numeric(6,2);
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS away_score numeric(6,2);
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS is_final boolean DEFAULT false;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS is_overtime boolean DEFAULT false;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS home_reg_score numeric(6,2);
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS away_reg_score numeric(6,2);

-- Function to grade a single game in sports.data
CREATE OR REPLACE FUNCTION grade_sports_data_game(p_game_id integer) RETURNS void AS $FUNC$
DECLARE
    rec RECORD;
    v_home_score numeric;
    v_away_score numeric;
    v_spread numeric;
    v_total numeric;
    v_cover integer := 0;
    v_cover_t integer := 0;
    v_cover_ml integer := 0;
    v_correct_gap integer := NULL;
    v_correct_gapt integer := NULL;
    v_correct_gapml integer := NULL;
BEGIN
    SELECT * INTO rec FROM sports.data WHERE id = p_game_id;
    IF rec.id IS NULL OR rec.home_score IS NULL OR rec.away_score IS NULL THEN
        RETURN;
    END IF;

    v_home_score := rec.home_score;
    v_away_score := rec.away_score;
    v_spread := COALESCE(rec.close_spread_pk, rec.close, 0.0);
    v_total := COALESCE(rec.close_total_pk, rec.close_t, 0.0);

    -- Cover ML:
    -- In Tennis, Moneyline match winner is determined by SETS won (home_reg_score vs away_reg_score),
    -- which may differ from total games won (home_score vs away_score).
    IF UPPER(COALESCE(rec.sport, '')) IN ('TEN', 'TENNIS') THEN
        IF rec.home_reg_score IS NOT NULL AND rec.away_reg_score IS NOT NULL AND (rec.home_reg_score > 0 OR rec.away_reg_score > 0) THEN
            IF rec.home_reg_score > rec.away_reg_score THEN
                v_cover_ml := 1;
            ELSIF rec.away_reg_score > rec.home_reg_score THEN
                v_cover_ml := -1;
            ELSE
                v_cover_ml := 0;
            END IF;
        ELSE
            IF v_home_score > v_away_score THEN
                v_cover_ml := 1;
            ELSIF v_away_score > v_home_score THEN
                v_cover_ml := -1;
            ELSE
                v_cover_ml := 0;
            END IF;
        END IF;
    ELSE
        -- Standard sports ML
        IF v_home_score > v_away_score THEN
            v_cover_ml := 1;
        ELSIF v_away_score > v_home_score THEN
            v_cover_ml := -1;
        ELSE
            v_cover_ml := 0;
        END IF;
    END IF;

    -- Cover Spread:
    -- In UFC / MMA, fight winner covers spread (avoiding duration - spread subtraction)
    IF UPPER(COALESCE(rec.sport, '')) IN ('UFC', 'MMA') THEN
        v_cover := v_cover_ml;
    ELSE
        IF (v_home_score + v_spread) > v_away_score THEN
            v_cover := 1;
        ELSIF (v_home_score + v_spread) < v_away_score THEN
            v_cover := -1;
        ELSE
            v_cover := 0;
        END IF;
    END IF;

    -- Cover Total: home_score + away_score vs total
    IF (v_home_score + v_away_score) > v_total THEN
        v_cover_t := 1;
    ELSIF (v_home_score + v_away_score) < v_total THEN
        v_cover_t := -1;
    ELSE
        v_cover_t := 0;
    END IF;

    -- Correct gap calculations matching model gap direction to cover outcome
    IF rec.gap IS NOT NULL AND v_cover != 0 THEN
        IF (rec.gap > 0 AND v_cover = 1) OR (rec.gap < 0 AND v_cover = -1) THEN
            v_correct_gap := 1;
        ELSE
            v_correct_gap := 0;
        END IF;
    END IF;

    IF rec.gap_t IS NOT NULL AND v_cover_t != 0 THEN
        IF (rec.gap_t > 0 AND v_cover_t = 1) OR (rec.gap_t < 0 AND v_cover_t = -1) THEN
            v_correct_gapt := 1;
        ELSE
            v_correct_gapt := 0;
        END IF;
    END IF;

    IF rec.gap_a IS NOT NULL AND v_cover_ml != 0 THEN
        IF (rec.gap_a > 0 AND v_cover_ml = 1) OR (rec.gap_a < 0 AND v_cover_ml = -1) THEN
            v_correct_gapml := 1;
        ELSE
            v_correct_gapml := 0;
        END IF;
    END IF;

    UPDATE sports.data
    SET cover = v_cover,
        cover_t = v_cover_t,
        cover_ml = v_cover_ml,
        correct_gap = v_correct_gap,
        correct_gapt = v_correct_gapt,
        correct_gapml = v_correct_gapml
    WHERE id = p_game_id;
END;
$FUNC$ LANGUAGE plpgsql;

-- Function to grade all ungraded completed games
-- Only grades games that are marked final (or have scores) and have not yet been graded
CREATE OR REPLACE FUNCTION grade_all_completed_games(p_force boolean DEFAULT false) RETURNS integer AS $FUNC$
DECLARE
    g RECORD;
    cnt integer := 0;
BEGIN
    FOR g IN 
        SELECT id 
        FROM sports.data 
        WHERE home_score IS NOT NULL 
          AND away_score IS NOT NULL
          AND (p_force OR is_final = TRUE)
          AND (p_force OR cover IS NULL OR cover_t IS NULL OR cover_ml IS NULL)
    LOOP
        PERFORM grade_sports_data_game(g.id);
        cnt := cnt + 1;
    END LOOP;
    RETURN cnt;
END;
$FUNC$ LANGUAGE plpgsql;

-- Trigger Function to automatically calculate gap, gap_t, and gap_a
-- whenever cash* or tickets* columns are inserted or updated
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

