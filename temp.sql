--
-- PostgreSQL database dump
--

-- Dumped from database version 15.8 (Homebrew)
-- Dumped by pg_dump version 15.8 (Homebrew)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: temp; Type: SCHEMA; Schema: -; Owner: postgres
--

CREATE SCHEMA IF NOT EXISTS temp;


ALTER SCHEMA temp OWNER TO postgres;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: picks; Type: TABLE; Schema: temp; Owner: postgres
--

CREATE TABLE IF NOT EXISTS temp.picks (
    mid integer,
    vsingameid text,
    sport varchar(3),
    expert_name text,
    prop boolean,
    result boolean,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP,
    modified_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP,
    --score real,
    score_openai real,
    score_gemini real,
    score_claude real,
    score_ai real,
    average_score real,
    slack_message_id double precision,
    pick_text text,
    prediction_openai_text text,
    prediction_gemini_text text,
    prediction_claude_text text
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
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS average_score real;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS slack_message_id double precision;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pick_text text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_openai_text text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_gemini_text text;
ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_claude_text text;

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


ALTER TABLE temp.picks OWNER TO postgres;

--
-- Name: rd; Type: TABLE; Schema: temp; Owner: postgres
--

CREATE TABLE IF NOT EXISTS temp.rd (
    rot integer NOT NULL,
    gap_a integer,
    sharp integer,
    bigmoney integer,
    prosystems integer,
    model integer,
    experts integer,
    type integer,
    big_bet double precision
);


ALTER TABLE temp.rd OWNER TO postgres;

--
-- Name: rd_rot_seq; Type: SEQUENCE; Schema: temp; Owner: postgres
--

CREATE SEQUENCE IF NOT EXISTS temp.rd_rot_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER TABLE temp.rd_rot_seq OWNER TO postgres;

--
-- Name: rd_rot_seq; Type: SEQUENCE OWNED BY; Schema: temp; Owner: postgres
--

ALTER SEQUENCE temp.rd_rot_seq OWNED BY temp.rd.rot;


--
-- Name: rd rot; Type: DEFAULT; Schema: temp; Owner: postgres
--

ALTER TABLE ONLY temp.rd ALTER COLUMN rot SET DEFAULT nextval('temp.rd_rot_seq'::regclass);


--
-- Name: rd rd_pkey; Type: CONSTRAINT; Schema: temp; Owner: postgres
--

ALTER TABLE ONLY temp.rd DROP CONSTRAINT IF EXISTS rd_pkey;
ALTER TABLE ONLY temp.rd
    ADD CONSTRAINT rd_pkey PRIMARY KEY (rot);


--
-- Name: picks update_picks_modtime; Type: TRIGGER; Schema: temp; Owner: postgres
--

DROP TRIGGER IF EXISTS update_picks_modtime ON temp.picks;
CREATE OR REPLACE FUNCTION public.update_modified_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.modified_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER update_picks_modtime BEFORE UPDATE ON temp.picks FOR EACH ROW EXECUTE FUNCTION public.update_modified_column();

-- Negative values (e.g. -1 = failed/pending) are treated as null.
CREATE OR REPLACE FUNCTION temp.compute_average_score()
RETURNS TRIGGER AS $$
DECLARE
    openai real;
    gemini real;
    gpt_oss real;
    claude real;
    score_total real := 0;
    score_count integer := 0;
BEGIN
    -- Strictly average the 3 main models: OpenAI, Gemini, and GPT-OSS.
    -- If GPT-OSS returns a 5/10 score, exclude it and try to use Claude instead.
    openai := COALESCE(
        CASE WHEN NEW.score_openai IS NOT NULL AND NEW.score_openai >= 0 THEN NEW.score_openai ELSE NULL END,
        CASE WHEN NEW.score_ai IS NOT NULL AND NEW.score_ai >= 0 THEN NEW.score_ai ELSE NULL END
    );
    gemini := CASE WHEN NEW.score_gemini IS NOT NULL AND NEW.score_gemini >= 0 THEN NEW.score_gemini ELSE NULL END;
    gpt_oss := COALESCE(
        CASE WHEN NEW.score_gpt_oss IS NOT NULL AND NEW.score_gpt_oss >= 0 THEN NEW.score_gpt_oss ELSE NULL END,
        CASE WHEN NEW.gpt_oss_score IS NOT NULL AND NEW.gpt_oss_score >= 0 THEN NEW.gpt_oss_score ELSE NULL END
    );
    claude := CASE WHEN NEW.score_claude IS NOT NULL AND NEW.score_claude >= 0 THEN NEW.score_claude ELSE NULL END;

    IF openai IS NOT NULL THEN
        score_total := score_total + openai;
        score_count := score_count + 1;
    END IF;
    IF gemini IS NOT NULL THEN
        score_total := score_total + gemini;
        score_count := score_count + 1;
    END IF;

    IF gpt_oss IS NOT NULL THEN
        IF ABS(gpt_oss - 5.0) < 0.001 THEN
            -- GPT-OSS returned 5/10: don't use it, try to use Claude instead
            IF claude IS NOT NULL THEN
                score_total := score_total + claude;
                score_count := score_count + 1;
            END IF;
        ELSE
            score_total := score_total + gpt_oss;
            score_count := score_count + 1;
        END IF;
    END IF;

    IF score_count > 0 THEN
        NEW.average_score := ROUND((score_total / score_count)::numeric, 2);
    ELSE
        NEW.average_score := NULL;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS compute_avg_score ON temp.picks;
CREATE TRIGGER compute_avg_score
BEFORE INSERT OR UPDATE OF score_openai, score_ai, score_gemini, score_gpt_oss, gpt_oss_score, score_claude, score_grok
ON temp.picks
FOR EACH ROW
EXECUTE FUNCTION temp.compute_average_score();


-- Extract sport code from vsingameid
CREATE OR REPLACE FUNCTION temp.extract_sport_from_vsingameid()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.vsingameid IS NOT NULL THEN
        NEW.sport := LEFT(UPPER(substring(NEW.vsingameid from '([A-Za-z]+)')),3);
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_extract_sport ON temp.picks;
CREATE TRIGGER trg_extract_sport
BEFORE INSERT OR UPDATE OF vsingameid ON temp.picks
FOR EACH ROW
EXECUTE FUNCTION temp.extract_sport_from_vsingameid();


--
-- PostgreSQL database dump complete
--
