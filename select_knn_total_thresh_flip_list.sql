WITH knn as (SELECT 
d.away_team,
d.home_team,
to_char(d.date, 'MON/DD/YY') as pretty_date,
d.date,
d.rot,
d.ou_cash,
d.open_t-d.close_t as omc,
d.cash_t,
d.tickets_t,
d.picks_t,
d.cover_t,
d.big_bet_t,
round(d.ratio_t,2)::float as ratio_t,
case when d.cover_t>0 then 1 else 0 end as cover_b,
--abs( ((d.cash_t-m.cash_t)/s.cash_t) - ((cur.cash_t-m.cash_t)/s.cash_t) ) + 
    --abs( ((d.tickets_t-m.tickets_t)/s.tickets_t) - ((cur.tickets_t-m.tickets_t)/s.tickets_t) ) +
    --abs( (((d.tickets_t-d.cash_t)-m.gap_t)/s.gap_t) - (((cur.tickets_t-cur.cash_t)-m.gap_t)/s.gap_t) ) +
    --abs( (((d.open_t-d.close_t)-m.omc)/s.omc) - (((cur.open_t-cur.close_t)-m.omc)/s.omc) ) +
   -- abs( ((d.ou_cash-m.ou_cash)/s.ou_cash) - ((cur.ou_cash-m.ou_cash)/s.ou_cash) ) +
    abs( ((d.big_bet_t-m.big_bet_t)/s.big_bet_t) - ((cur.big_bet_t-m.big_bet_t)/s.big_bet_t) ) +
    --abs( ((d.picks_t-m.picks_t)/s.picks_t) - ((cur.picks_t-m.picks_t)/s.picks_t) ) +
    abs( ((d.ratio_t-m.ratio_t)/s.ratio_t) - ((cur.ratio_t-m.ratio_t)/s.ratio_t) ) 
as delta
FROM sports.data d JOIN sports.std_dev_total as s ON s.sp = LEFT(d.sport,3) JOIN sports.average_total as m on m.sp = LEFT(d.sport,3) 
JOIN sports.data as cur on cur.id = %s
WHERE LEFT(d.sport,3)=LEFT(cur.sport,3) and d.raw_tix_sum != 0 and d.cover_t !=0 
--d.id != cur.id  
UNION 
SELECT 
d.away_team,
d.home_team,
to_char(d.date, 'MON/DD/YY') as pretty_date,
d.date,
d.rot,
d.ou_cash,
d.open_t-d.close_t as omc,
d.cash_t,
d.tickets_t,
d.picks_t,
-d.cover_t,
-d.big_bet_t,
round(d.ratio_t,2)::float as ratio_t,
case when d.cover_t>0 then 0 else 1 end as cover_b,
--abs( ((d.cash_t-m.cash_t)/s.cash_t) - ((cur.cash_t-m.cash_t)/s.cash_t) ) + 
    --abs( ((d.tickets_t-m.tickets_t)/s.tickets_t) - ((cur.tickets_t-m.tickets_t)/s.tickets_t) ) +
    --abs( (((d.tickets_t-d.cash_t)-m.gap_t)/s.gap_t) - (((cur.tickets_t-cur.cash_t)-m.gap_t)/s.gap_t) ) +
    --abs( (((d.open_t-d.close_t)-m.omc)/s.omc) - (((cur.open_t-cur.close_t)-m.omc)/s.omc) ) +
   -- abs( ((d.ou_cash-m.ou_cash)/s.ou_cash) - ((cur.ou_cash-m.ou_cash)/s.ou_cash) ) +
    abs( ((d.big_bet_t-m.big_bet_t)/s.big_bet_t) - ((-cur.big_bet_t-m.big_bet_t)/s.big_bet_t) ) +
    --abs( ((d.picks_t-m.picks_t)/s.picks_t) - ((cur.picks_t-m.picks_t)/s.picks_t) ) +
    abs( ((d.ratio_t-m.ratio_t)/s.ratio_t) - ((cur.ratio_t-m.ratio_t)/s.ratio_t) ) 
as delta
FROM sports.data d JOIN sports.std_dev_total as s ON s.sp = LEFT(d.sport,3) JOIN sports.average_total as m on m.sp = LEFT(d.sport,3) 
JOIN sports.data as cur on cur.id = %s
WHERE LEFT(d.sport,3)=LEFT(cur.sport,3) and d.raw_tix_sum != 0 and d.cover_t !=0 and abs(d.big_bet_t)>0
--and d.id != cur.id  
ORDER by delta asc limit 12
) 
SELECT round(delta::numeric,2)::float as d, 
pretty_date, rot, away_team, home_team, cash_t, tickets_t, round(omc::numeric,3)::float, ou_cash, big_bet_t, ratio_t, cover_t from knn
