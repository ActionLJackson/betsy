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
abs( ((d.cash-m.cash)/s.cash) - ((cur.cash-m.cash)/s.cash) ) + 
--    abs( ((d.tickets-m.tickets)/s.tickets) - ((cur.tickets-m.tickets)/s.tickets) ) +
    abs( (((d.tickets-d.cash)-m.gap)/s.gap) - (((cur.tickets-cur.cash)-m.gap)/s.gap) ) +
    abs( (((d.open-d.close)-m.omc)/s.omc) - (((cur.open-cur.close)-m.omc)/s.omc) ) +
    --abs( ((d.wager_sum-s.wager_sum)/m.wager_sum) - ((cur.wager_sum-s.wager_sum)/m.wager_sum) )
    abs( ((d.big_bet-m.big_bet)/s.big_bet) - ((cur.big_bet-m.big_bet)/s.big_bet) ) +
    -- abs( ((d.picks-m.picks)/s.picks) - ((cur.picks-m.picks)/s.picks) ) +
    abs( ((d.ratio-m.ratio)/s.ratio) - ((cur.ratio-m.ratio)/s.ratio) ) 
as delta
FROM sports.data d JOIN sports.std_dev as s ON s.sp = LEFT(d.sport,3) JOIN sports.average as m on m.sp = LEFT(d.sport,3) 
JOIN sports.data as cur on cur.id = %s
WHERE LEFT(d.sport,3)=LEFT(cur.sport,3) and d.raw_tix_sum != 0 order by delta asc) 
SELECT date, rot, away_team, home_team, cash, tickets, omc, wager_sum, cover, delta as rank from knn where delta<1
