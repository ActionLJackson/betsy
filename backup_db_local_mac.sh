

pg_dump -U postgres -h localhost -w --format=custom -Z9 --file=sports.bak sports
pg_dump -U postgres -h localhost -w --format=custom -Z9 --schema=public --file=public_schema.bak sports
pg_dump -U postgres -h localhost -w --format=custom -Z9 --schema=temp --file=temp.bak sports
cp *.bak ~/tmp
