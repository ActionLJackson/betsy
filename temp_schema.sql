CREATE DATABASE sports;
\c sports
CREATE SCHEMA temp;
DROP TABLE IF EXISTS temp.rd;
CREATE TABLE temp.rd (rot serial PRIMARY KEY, gap_a int4, sharp int, bigmoney int, prosystems int, model int, experts int, type int, big_bet double precision);
CREATE TABLE temp.picks (mid int, score real, result BOOLEAN default null, slack_message_id float);

