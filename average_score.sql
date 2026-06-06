-- Add score_ai, score_openai, score_gemini, and average_score columns if they don't exist yet
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='temp' AND table_name='picks' AND column_name='score_ai') THEN
        ALTER TABLE temp.picks ADD COLUMN score_ai real;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='temp' AND table_name='picks' AND column_name='score_openai') THEN
        ALTER TABLE temp.picks ADD COLUMN score_openai real;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='temp' AND table_name='picks' AND column_name='score_gemini') THEN
        ALTER TABLE temp.picks ADD COLUMN score_gemini real;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema='temp' AND table_name='picks' AND column_name='average_score') THEN
        ALTER TABLE temp.picks ADD COLUMN average_score real;
    END IF;
END $$;

-- Trigger function: compute average_score from (score_openai OR score_ai) and score_gemini.
-- If both are set, average them. If only one is set, use that one.
-- Negative values (e.g. -1 = failed/pending) are treated as null.
CREATE OR REPLACE FUNCTION compute_average_score()
RETURNS TRIGGER AS $$
DECLARE
    openai  real;
    gemini  real;
BEGIN
    -- Prefer score_openai, fallback to score_ai. Treat negative scores as null.
    openai := COALESCE(
        CASE WHEN NEW.score_openai IS NOT NULL AND NEW.score_openai >= 0 THEN NEW.score_openai ELSE NULL END,
        CASE WHEN NEW.score_ai     IS NOT NULL AND NEW.score_ai     >= 0 THEN NEW.score_ai     ELSE NULL END
    );
    gemini := CASE WHEN NEW.score_gemini  IS NOT NULL AND NEW.score_gemini  >= 0 THEN NEW.score_gemini  ELSE NULL END;

    IF openai IS NOT NULL AND gemini IS NOT NULL THEN
        NEW.average_score := (openai + gemini) / 2.0;
    ELSIF openai IS NOT NULL THEN
        NEW.average_score := openai;
    ELSIF gemini IS NOT NULL THEN
        NEW.average_score := gemini;
    ELSE
        NEW.average_score := NULL;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Drop existing trigger if present so this script is re-runnable
DROP TRIGGER IF EXISTS compute_avg_score ON temp.picks;

CREATE TRIGGER compute_avg_score
BEFORE INSERT OR UPDATE OF score_openai, score_ai, score_gemini
ON temp.picks
FOR EACH ROW
EXECUTE FUNCTION compute_average_score();
