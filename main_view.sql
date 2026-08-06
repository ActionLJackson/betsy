DROP VIEW main_view;
DROP VIEW main_view_total;
DROP VIEW tennis_view;
ALTER DATABASE sports SET TIMEZONE TO 'America/New_York';
CREATE VIEW main_view AS   
(select id,date::date, away_team, home_team, line_spread_dk as line, cash,tickets,tickets-cash as diff, 
cash_dk,tickets_dk, tickets_dk-cash_dk as diff_dk,cash_circa,tickets_circa, 
tickets_circa-cash_circa as diff_circa, 
wager_sum, wager_sum_ml,
(tickets-cash)+(tickets_dk-cash_dk)+(tickets_circa-cash_circa) as diff_all from sports.data 
WHERE date::date=now()::date and left(sport,3) in ('MLB','NBA','NHL','UFL','CFB','NFL','CBB','XFB'))
ORDER BY diff_all DESC;

CREATE VIEW main_view_total AS   
(select id,date::date, away_team, home_team, line_total_dk as line, cash_t,tickets_t,tickets_t-cash_t as diff_t, 
cash_dk_t,tickets_dk_t, tickets_dk_t-cash_dk_t as diff_dk_t,cash_circa_t,tickets_circa_t, 
tickets_circa_t-cash_circa_t as diff_circa_t, 
ou_cash,
(tickets_t-cash_t)+(tickets_dk_t-cash_dk_t)+(tickets_circa_t-cash_circa_t) as diff_all_t from sports.data 
WHERE date::date=now()::date and left(sport,3) in ('MLB','NBA','NHL','UFL','CFB','NFL','CBB','XFB'))
ORDER BY diff_all_t DESC;

CREATE VIEW tennis_view AS   
(select id,date::date, away_team, home_team, cash,tickets,tickets-cash as diff from sports.data 
WHERE date::date=now()::date and sport='dk-ten')
ORDER BY diff DESC;