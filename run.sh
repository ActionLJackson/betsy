docker container prune -f
docker volume prune -f
docker image prune -f
cd ~/git/betsy
git pull
docker build -t betsy:latest .
cd ~/git
docker run -v $(pwd)/selenium:/usr/workspace/selenium -v /etc/localtime:/etc/localtime:ro --network=host --log-driver=gcplogs betsy:latest
