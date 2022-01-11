WITH knn as (SELECT 
d.date,
d.rot,
d.ou_cash,
d.open_t-d.close_t as omc,
d.cash_t,
d.tickets_t,
d.picks_t,
d.cover_t,
case when d.cover_t>0 then 1 else 0 end as cover_b,
d.correct_bbt,
CASE WHEN d.correct_bbt < 0 THEN d.correct_bbt * 1.1 ELSE d.correct_bbt END as units,
CASE WHEN d.big_bet_t < 0 THEN -d.cover_t ELSE d.cover_t END as cover_bbt
FROM sports.data d JOIN sports.std_dev_total as s ON s.sp = LEFT(d.sport,3) JOIN sports.average_total as m on m.sp = LEFT(d.sport,3) 
JOIN sports.data as cur on cur.id = %s
WHERE d.raw_tix_sum != 0 and d.cover_t !=0 and d.id != cur.id and abs(d.big_bet_t)>=1000 and abs(d.big_bet)>=(abs(cur.big_bet_t)-(abs(cur.big_bet_t)*0.1)) and abs(d.ratio_t)>=(abs(cur.ratio_t)-(abs(cur.ratio_t)*0.1))  
and LEFT(d.sport,3)=LEFT(cur.sport,3) 
--ORDER by delta asc 
) 

SELECT (avg(correct_bbt) + 1) / 2 as p, avg(cover_bbt) as cover_margin, sum(correct_bbt) / NULLIF((sqrt(NULLIF(count(*),0) / 4)),0) as Z, NULLIF(count(*),0) as c,
sum(units) as net_profit,
sum(correct_bbt) as above_500,
sqrt(NULLIF(count(*),0)) / 4 as sigma, 
sqrt(NULLIF(count(*),0)) / 4  - abs(sum(correct_bbt)) as games_above
from knn 