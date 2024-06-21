docker container prune -f
docker volume prune -f
docker image prune -f
cd ~/betsy
git pull
docker build -f Dockerfile.wceuro -t betsy:wceuro .
docker build -f Dockerfile.tennis -t betsy:tennis .
cd ~/
docker run -v $(pwd)/selenium:/usr/workspace/selenium -v /etc/localtime:/etc/localtime:ro --network=host --log-driver=gcplogs betsy:wceuro
docker run -v $(pwd)/selenium:/usr/workspace/selenium -v /etc/localtime:/etc/localtime:ro --network=host --log-driver=gcplogs betsy:tennis
