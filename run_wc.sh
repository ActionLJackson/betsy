docker container prune -f
docker volume prune -f
docker image prune -f
cd ~/betsy
git pull
docker build -f Dockerfile.wc -t betsy:wc .
cd ~/
docker run -v $(pwd)/selenium:/usr/workspace/selenium -v /etc/localtime:/etc/localtime:ro --network=host --log-driver=gcplogs betsy:wc
