FROM joyzoursky/python-chromedriver:2.7-selenium

RUN pip install bs4 twilio psycopg2
RUN apt-get update && apt-get install -y cron

COPY hello-cron /etc/cron.d/hello-cron

# Give execution rights on the cron job
RUN chmod 0644 /etc/cron.d/hello-cron

# Apply cron job
RUN crontab /etc/cron.d/hello-cron

# Create the log file to be able to run tail
RUN touch /var/log/cron.log

# Run the command on container startup
COPY *.py /usr/workspace/
CMD ["cron", "-f"]

