FROM joyzoursky/python-chromedriver:2.7-selenium

RUN pip install bs4 twilio psycopg2 slackclient
ENV TZ="America/New_York"
COPY *.py /usr/workspace/
COPY *.sql /usr/workspace/
COPY cookies.txt /usr/workspace/
WORKDIR /usr/workspace
RUN mkdir -p pregame_side/detail
RUN mkdir -p pregame/detail
RUN mkdir -p pregame_ml/detail
CMD ["python", "monitor.py"]

