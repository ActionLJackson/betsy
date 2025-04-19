DROP VIEW main_view;
CREATE VIEW main_view AS   
(select id,date::date, away_team, home_team, cash,tickets,tickets-cash as diff, 
cash_dk,tickets_dk, tickets_dk-cash_dk as diff_dk,cash_circa,tickets_circa, 
tickets_circa-cash_circa as diff_circa, 
(tickets-cash)+(tickets_dk-cash_dk)+(tickets_circa-cash_circa) as diff_all from sports.data 
WHERE date::date=now()::date and left(sport,3) in ('MLB','NBA','NHL','UFL'))
ORDER BY diff_all DESC;