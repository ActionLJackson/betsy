docker run -it --network=host postgres pg_dump -h localhost -U postgres -w --format=custom -Z9 sports > betsy.bak
git add betsy.bak
git commit -m "sports data update from server"
git push origin master
