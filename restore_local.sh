git pull
psql -U postgres -h localhost sports < drop_sports_data.sql
pg_restore -U postgres -h localhost -O --disable-triggers -d sports sports.bak
psql -U postgres -h localhost sports < refresh_view.sql
if [ -f public_schema.bak ]; then
  pg_restore -U postgres -h localhost -O --clean --if-exists -d sports public_schema.bak
fi
psql -U postgres -h localhost sports < alter_temp_picks.sql
