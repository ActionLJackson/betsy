git pull
psql -U postgres -h localhost sports < drop_sports_data.sql
docker run -it --network=host -v $(pwd):/tmp postgres:13.1 /bin/bash -c "pg_restore -U postgres -h localhost -O --disable-triggers -d sports /tmp/betsy.bak"
psql -U postgres -h localhost sports < refresh_view.sql
