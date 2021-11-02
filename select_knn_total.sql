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
abs( ((d.cash_t-m.cash_t)/s.cash_t) - ((cur.cash_t-m.cash_t)/s.cash_t) ) + 
    abs( ((d.tickets_t-m.tickets_t)/s.tickets_t) - ((cur.tickets_t-m.tickets_t)/s.tickets_t) ) +
    abs( (((d.tickets_t-d.cash_t)-m.gap_t)/s.gap_t) - (((cur.tickets_t-cur.cash_t)-m.gap_t)/s.gap_t) ) +
    abs( (((d.open_t-d.close_t)-m.omc)/s.omc) - (((cur.open_t-cur.close_t)-m.omc)/s.omc) ) +
    abs( ((d.ou_cash-s.ou_cash)/m.ou_cash) - ((cur.ou_cash-s.ou_cash)/m.ou_cash) ) 
as delta
FROM sports.data d JOIN sports.std_dev_total as s ON s.sp = LEFT(d.sport,3) JOIN sports.average_total as m on m.sp = LEFT(d.sport,3) 
JOIN sports.data as cur on cur.id = %s
WHERE LEFT(d.sport,3)=LEFT(cur.sport,3) and d.raw_tix_sum != 0 and d.cover_t !=0 and d.id != cur.id order by delta asc limit 10) 
SELECT avg(cover_b) as p, avg(cover_t) as cover_margin, 1/avg(delta+0.0000001) as rank from knn
