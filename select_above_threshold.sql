WITH knn as (SELECT 
d.away_team,
d.home_team,
to_char(d.date, 'MON/DD/YY') as date,
d.rot,
d.wager_sum,
d.raw_tix_sum,
d.open-d.close as omc,
d.cash,
d.tickets,
d.picks,
d.cover,
case when d.cover>0 then 1 else 0 end as cover_b,
d.big_bet,
d.ratio,
d.correct_bb,
CASE WHEN d.correct_bb < 0 THEN d.correct_bb * 1.1 ELSE d.correct_bb END as units,
CASE WHEN d.big_bet < 0 THEN -d.cover ELSE d.cover END as cover_bb
FROM sports.data d JOIN sports.std_dev as s ON s.sp = LEFT(d.sport,3) JOIN sports.average as m on m.sp = LEFT(d.sport,3) 
JOIN sports.data as cur on cur.id = %s
WHERE LEFT(d.sport,3)=LEFT(cur.sport,3) and d.raw_tix_sum != 0 and abs(d.big_bet)>=abs(cur.big_bet) and abs(d.ratio)>=abs(cur.ratio) 
--SELECT date, rot, away_team, home_team, cash, tickets, omc, wager_sum, cover, 
)
SELECT (avg(correct_bb) + 1) / 2 as p, avg(cover_bb) as cover_margin, sum(correct_bb) / NULLIF((sqrt(NULLIF(count(*),0) / 4)),0) as Z, count(*) as c,
sum(units) as net_profit,
sum(correct_bb) as above_500,
sqrt(count(*)) / 4 as sigma, 
sqrt(count(*)) / 4  - abs(sum(correct_bb)) as games_above
from knn 
