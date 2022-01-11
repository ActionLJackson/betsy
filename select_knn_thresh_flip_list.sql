WITH knn as (SELECT 
d.id,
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
round(d.ratio,2)::float as ratio,
d.big_bet,
case when d.cover>0 then 1 else 0 end as cover_b,
--abs( ((d.cash-m.cash)/s.cash) - ((cur.cash-m.cash)/s.cash) ) + 
   -- abs( ((d.tickets-m.tickets)/s.tickets) - ((cur.tickets-m.tickets)/s.tickets) ) +
   -- abs( (((d.tickets-d.cash)-m.gap)/s.gap) - (((cur.tickets-cur.cash)-m.gap)/s.gap) ) +
    -- abs( (((d.open-d.close)-m.omc)/s.omc) - (((cur.open-cur.close)-m.omc)/s.omc) ) +
    --abs( ((d.wager_sum-s.wager_sum)/m.wager_sum) - ((cur.wager_sum-s.wager_sum)/m.wager_sum) )
    abs( ((d.big_bet-m.big_bet)/s.big_bet) - ((cur.big_bet-m.big_bet)/s.big_bet) ) +
    -- abs( ((d.picks-m.picks)/s.picks) - ((cur.picks-m.picks)/s.picks) ) +
    abs( ((d.ratio-m.ratio)/s.ratio) - ((cur.ratio-m.ratio)/s.ratio) ) 
as delta
FROM sports.data d 
JOIN sports.std_dev as s ON s.sp = LEFT(d.sport,3) JOIN sports.average as m on m.sp = LEFT(d.sport,3) 
-- LEFT JOIN sports.std_dev_all as s on 1=1 LEFT JOIN sports.average_all as m on 1=1
JOIN sports.data as cur on cur.id = %s
WHERE d.ratio != 0 and d.cover !=0 and d.id != cur.id and abs(d.big_bet)>0 
    and LEFT(d.sport,3)=LEFT(cur.sport,3)
--ORDER by delta asc limit 5)
UNION 
SELECT 
d.id,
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
-d.cover,
round(d.ratio,2)::float as ratio,
-d.big_bet,
case when d.cover>0 then 0 else 1 end as cover_b,
   -- abs( ((d.cash-m.cash)/s.cash) - (((100-cur.cash)-m.cash)/s.cash) ) + 
   -- abs( ((d.tickets-m.tickets)/s.tickets) - ((cur.tickets-m.tickets)/s.tickets) ) +
   -- abs( (((d.tickets-d.cash)-m.gap)/s.gap) - (((cur.tickets-cur.cash)-m.gap)/s.gap) ) +
    --abs( (((d.open-d.close)-m.omc)/s.omc) - ((-(cur.open-cur.close)-m.omc)/s.omc) ) +
    --abs( ((d.wager_sum-s.wager_sum)/m.wager_sum) - ((cur.wager_sum-s.wager_sum)/m.wager_sum) )
    abs( ((d.big_bet-m.big_bet)/s.big_bet) - ((-cur.big_bet-m.big_bet)/s.big_bet) ) +
    -- abs( ((d.picks-m.picks)/s.picks) - ((cur.picks-m.picks)/s.picks) ) +
    abs( ((d.ratio-m.ratio)/s.ratio) - ((cur.ratio-m.ratio)/s.ratio) ) 
as delta
FROM sports.data d 
JOIN sports.std_dev as s ON s.sp = LEFT(d.sport,3) JOIN sports.average as m on m.sp = LEFT(d.sport,3) 
-- LEFT JOIN sports.std_dev_all as s on 1=1 LEFT JOIN sports.average_all as m on 1=1
JOIN sports.data as cur on cur.id = %s
WHERE d.ratio != 0 and d.cover !=0 and d.id != cur.id and abs(d.big_bet)>0 
    and LEFT(d.sport,3)=LEFT(cur.sport,3)
ORDER by delta asc 
limit 10)
SELECT round(delta::numeric,2)::float as rank, id, date, rot, away_team, home_team, cash, tickets, picks, omc, wager_sum, big_bet, ratio,cover from knn order by delta asc
