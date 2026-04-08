git pull
psql -U postgres -h localhost sports < drop_sports_data.sql
pg_restore -U postgres -h localhost -O --disable-triggers -d sports sports.bak
psql -U postgres -h localhost sports < refresh_view.sql
psql -U postgres -h localhost sports < new_schema.sql
