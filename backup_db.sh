set -e

pg_dump -U postgres -h localhost -w --format=custom -Z9 --file=sports.bak sports
pg_dump -U postgres -h localhost -w --format=custom -Z9 --schema=public --file=public_schema.bak sports
pg_dump -U postgres -h localhost -w --format=custom -Z9 --schema=temp --file=temp.bak sports
git add sports.bak public_schema.bak temp.bak
git commit -m "sports data update"
git push origin master2
