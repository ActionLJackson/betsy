CREATE DATABASE sports;
\c sports
CREATE SCHEMA temp;
DROP TABLE IF EXISTS temp.rd;
CREATE TABLE temp.rd (rot serial PRIMARY KEY, gap_a int4, sharp int, bigmoney int, prosystems int, model int, experts int, type int, big_bet double precision);
CREATE TABLE temp.picks (mid int, score_openai real, score_gemini real, score_average_ai real, result BOOLEAN default null, slack_message_id float, vsingameid text);

