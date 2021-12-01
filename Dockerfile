FROM joyzoursky/python-chromedriver:2.7-selenium

RUN pip install bs4 twilio psycopg2 slackclient

COPY *.py /usr/workspace/
COPY *.sql /usr/workspace/
WORKDIR /usr/workspace
RUN mkdir -p pregame_side/detail
RUN mkdir -p pregame/detail
CMD ["python", "monitor.py"]

