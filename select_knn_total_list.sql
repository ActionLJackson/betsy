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
case when d.cover>0 then 1 else 0 end as cover_b,
abs( ((d.cash_t-m.cash_t)/s.cash_t) - ((cur.cash_t-m.cash_t)/s.cash_t) ) + 
    abs( ((d.tickets_t-m.tickets_t)/s.tickets_t) - ((cur.tickets_t-m.tickets_t)/s.tickets_t) ) +
    abs( (((d.tickets_t-d.cash_t)-m.gap_t)/s.gap_t) - (((cur.tickets_t-cur.cash_t)-m.gap_t)/s.gap_t) ) +
    abs( (((d.open_t-d.close_t)-m.omc)/s.omc) - (((cur.open_t-cur.close_t)-m.omc)/s.omc) ) +
    abs( ((d.ou_cash-m.ou_cash)/s.ou_cash) - ((cur.ou_cash-m.ou_cash)/s.ou_cash) ) 
as delta
FROM sports.data d JOIN sports.std_dev_total as s ON s.sp = LEFT(d.sport,3) JOIN sports.average_total as m on m.sp = LEFT(d.sport,3) 
JOIN sports.data as cur on cur.id = %s
WHERE LEFT(d.sport,3)=LEFT(cur.sport,3) and d.raw_tix_sum != 0 order by delta asc limit 11) 
SELECT pretty_date, rot, away_team, home_team, cash_t, tickets_t, omc, ou_cash, cover_t, delta as rank from knn
