pg_dump -U postgres -h localhost -w --format=custom -Z9 --file=sports.bak sports
git add sports.bak
git commit -m "sports data update"
git push origin master
