FROM joyzoursky/python-chromedriver:2.7-selenium

RUN pip install bs4 twilio psycopg2

COPY *.py /usr/workspace/
COPY selenium /usr/workspace/selenium

WORKDIR /usr/workspace/
CMD ["python", "monitor.py"]
