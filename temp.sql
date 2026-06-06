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
    --score_ai real,
    average_score real,
    slack_message_id double precision
);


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
CREATE TRIGGER update_picks_modtime BEFORE UPDATE ON temp.picks FOR EACH ROW EXECUTE FUNCTION public.update_modified_column();

-- Negative values (e.g. -1 = failed/pending) are treated as null.
CREATE OR REPLACE FUNCTION temp.compute_average_score()
RETURNS TRIGGER AS $$
DECLARE
    openai  real;
    gemini  real;
BEGIN
    -- Prefer score_openai, fallback to score_ai. Treat negative scores as null.
    openai := CASE WHEN NEW.score_openai IS NOT NULL AND NEW.score_openai >= 0 THEN NEW.score_openai ELSE NULL END;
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

DROP TRIGGER IF EXISTS compute_avg_score ON temp.picks;
CREATE TRIGGER compute_avg_score
BEFORE INSERT OR UPDATE OF score_openai, score_gemini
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

