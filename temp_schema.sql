CREATE SCHEMA temp;
DROP TABLE IF EXISTS temp.rd;
CREATE TABLE temp.rd (rot serial PRIMARY KEY, gap_a int4, crt int, stm int, rlm int, mny int, type int, big_bet double precision);
