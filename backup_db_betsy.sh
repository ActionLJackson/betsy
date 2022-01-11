docker run -it --network=host -v $(pwd):/tmp postgres:13.1 pg_dump -h localhost -U postgres -w --format=custom -Z9 --file /tmp/betsy.bak sports
git add betsy.bak
git commit -m "sports data update from server"
git push origin master
