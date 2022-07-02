cd /home/vagrant/selenium
gsutil -m cp *.gz gs://betsy-data/
docker container prune -f
docker volume prune -f
docker image prune -f
cd /home/vagrant/betsy
git pull
docker build -t betsy:latest .
cd /home/vagrant/
docker run -v $(pwd)/selenium:/usr/workspace/selenium -v /etc/localtime:/etc/localtime:ro --network=host -e FIRST_RUN=1 --log-driver=gcplogs --log-opt env=FIRST_RUN betsy:latest
