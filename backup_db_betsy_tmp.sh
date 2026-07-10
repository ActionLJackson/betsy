set -e

docker run -it --network=host -v $(pwd):/tmp postgres:13.1 pg_dump -h localhost -U postgres -w --format=custom -Z9 --file /tmp/betsy-tmp.bak sports
docker run -it --network=host -v $(pwd):/tmp postgres:13.1 pg_dump -h localhost -U postgres -w --format=custom -Z9 --schema=public --file /tmp/public_schema-tmp.bak sports
