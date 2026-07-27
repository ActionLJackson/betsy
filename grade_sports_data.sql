-- Ensure columns exist
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cover_ml integer;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS home_score integer;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS away_score integer;

-- Function to grade a single game in sports.data
CREATE OR REPLACE FUNCTION grade_sports_data_game(p_game_id integer) RETURNS void AS $FUNC$
DECLARE
    rec RECORD;
    v_home_score integer;
    v_away_score integer;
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

    -- Cover ML: 1 for Home win, -1 for Away win, 0 for Tie
    IF v_home_score > v_away_score THEN
        v_cover_ml := 1;
    ELSIF v_away_score > v_home_score THEN
        v_cover_ml := -1;
    ELSE
        v_cover_ml := 0;
    END IF;

    -- Cover Spread: home_score + spread vs away_score
    IF (v_home_score + v_spread) > v_away_score THEN
        v_cover := 1;
    ELSIF (v_home_score + v_spread) < v_away_score THEN
        v_cover := -1;
    ELSE
        v_cover := 0;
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
CREATE OR REPLACE FUNCTION grade_all_completed_games() RETURNS integer AS $FUNC$
DECLARE
    g RECORD;
    cnt integer := 0;
BEGIN
    FOR g IN SELECT id FROM sports.data WHERE home_score IS NOT NULL AND away_score IS NOT NULL LOOP
        PERFORM grade_sports_data_game(g.id);
        cnt := cnt + 1;
    END LOOP;
    RETURN cnt;
END;
$FUNC$ LANGUAGE plpgsql;
