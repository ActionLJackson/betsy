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

CREATE SCHEMA temp;


ALTER SCHEMA temp OWNER TO postgres;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: picks; Type: TABLE; Schema: temp; Owner: postgres
--

CREATE TABLE temp.picks (
    mid integer,
    result boolean,
    created_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP,
    modified_at timestamp with time zone DEFAULT CURRENT_TIMESTAMP,
    score real
);


ALTER TABLE temp.picks OWNER TO postgres;

--
-- Name: rd; Type: TABLE; Schema: temp; Owner: postgres
--

CREATE TABLE temp.rd (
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

CREATE SEQUENCE temp.rd_rot_seq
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

ALTER TABLE ONLY temp.rd
    ADD CONSTRAINT rd_pkey PRIMARY KEY (rot);


--
-- Name: picks update_picks_modtime; Type: TRIGGER; Schema: temp; Owner: postgres
--

CREATE TRIGGER update_picks_modtime BEFORE UPDATE ON temp.picks FOR EACH ROW EXECUTE FUNCTION public.update_modified_column();


--
-- PostgreSQL database dump complete
--

