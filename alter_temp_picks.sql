-- Idempotent temp.picks schema bootstrap for restored or older local DBs.
-- Run after importing an older sports DB:
--   psql -U postgres sports -f alter_temp_picks.sql

-- DraftKings lines are stored separately from legacy Pregame/Pikkit line fields.
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_spread_dk double precision;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_total_dk double precision;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_moneyline_dk double precision;

-- Stable Pikkit event ID used for exact single-game refreshes.
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS pk_id text;

-- SportsBettingDime percentages use the same away/over orientation as DK.
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_sbd numeric;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_sbd numeric;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_sbd_t numeric;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_sbd_t numeric;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS tickets_sbd_ml numeric;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS cash_sbd_ml numeric;
ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS modified_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP;

CREATE SCHEMA IF NOT EXISTS temp;

CREATE TABLE IF NOT EXISTS temp.picks (
    mid integer
);

ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS mid integer;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS vsingameid text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS sport varchar(3);
ALTER TABLE temp.picks ALTER COLUMN sport TYPE varchar(3) USING LEFT(sport::text, 3);
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS expert_name text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prop boolean;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS result boolean;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS modified_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_ai real;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_openai real;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_gemini real;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_claude real;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_grok real;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_kimi real;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS average_score real;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS slack_message_id double precision;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pick_text text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_openai_text text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_gemini_text text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_claude_text text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_grok_text text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_kimi_text text;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'temp'
          AND table_name = 'picks'
          AND column_name = 'score_average_ai'
    ) THEN
        UPDATE temp.picks
        SET average_score = score_average_ai
        WHERE average_score IS NULL;
    END IF;
END $$;

CREATE OR REPLACE FUNCTION public.update_modified_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.modified_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS update_sports_data_modtime ON sports.data;
CREATE TRIGGER update_sports_data_modtime
BEFORE UPDATE ON sports.data
FOR EACH ROW
EXECUTE FUNCTION public.update_modified_column();

DROP TRIGGER IF EXISTS update_picks_modtime ON temp.picks;
CREATE TRIGGER update_picks_modtime
BEFORE UPDATE ON temp.picks
FOR EACH ROW
EXECUTE FUNCTION public.update_modified_column();

CREATE OR REPLACE FUNCTION temp.compute_average_score()
RETURNS TRIGGER AS $$
DECLARE
    openai real;
    gemini real;
    claude real;
    grok real;
    kimi real;
    score_total real := 0;
    score_count integer := 0;
BEGIN
    openai := COALESCE(
        CASE WHEN NEW.score_openai IS NOT NULL AND NEW.score_openai >= 0 THEN NEW.score_openai ELSE NULL END,
        CASE WHEN NEW.score_ai IS NOT NULL AND NEW.score_ai >= 0 THEN NEW.score_ai ELSE NULL END
    );
    gemini := CASE WHEN NEW.score_gemini IS NOT NULL AND NEW.score_gemini >= 0 THEN NEW.score_gemini ELSE NULL END;
    claude := CASE WHEN NEW.score_claude IS NOT NULL AND NEW.score_claude >= 0 THEN NEW.score_claude ELSE NULL END;
    grok := CASE WHEN NEW.score_grok IS NOT NULL AND NEW.score_grok >= 0 THEN NEW.score_grok ELSE NULL END;
    kimi := CASE WHEN NEW.score_kimi IS NOT NULL AND NEW.score_kimi >= 0 THEN NEW.score_kimi ELSE NULL END;

    IF openai IS NOT NULL THEN
        score_total := score_total + openai;
        score_count := score_count + 1;
    END IF;
    IF gemini IS NOT NULL THEN
        score_total := score_total + gemini;
        score_count := score_count + 1;
    END IF;
    IF claude IS NOT NULL THEN
        score_total := score_total + claude;
        score_count := score_count + 1;
    END IF;
    IF grok IS NOT NULL THEN
        score_total := score_total + grok;
        score_count := score_count + 1;
    END IF;
    IF kimi IS NOT NULL THEN
        score_total := score_total + kimi;
        score_count := score_count + 1;
    END IF;

    IF score_count > 0 THEN
        NEW.average_score := score_total / score_count;
    ELSE
        NEW.average_score := NULL;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS compute_avg_score ON temp.picks;
CREATE TRIGGER compute_avg_score
BEFORE INSERT OR UPDATE OF score_openai, score_ai, score_gemini, score_claude, score_grok, score_kimi
ON temp.picks
FOR EACH ROW
EXECUTE FUNCTION temp.compute_average_score();

CREATE OR REPLACE FUNCTION temp.extract_sport_from_vsingameid()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.vsingameid IS NOT NULL THEN
        NEW.sport := LEFT(UPPER(substring(NEW.vsingameid from '([A-Za-z]+)')), 3);
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_extract_sport ON temp.picks;
CREATE TRIGGER trg_extract_sport
BEFORE INSERT OR UPDATE OF vsingameid ON temp.picks
FOR EACH ROW
EXECUTE FUNCTION temp.extract_sport_from_vsingameid();
