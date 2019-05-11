FROM joyzoursky/python-chromedriver:2.7-selenium

RUN pip install bs4 twilio

ADD monitor_sides.py /usr/workspace/monitor_sides.py
ADD test5.py /usr/workspace/test5.py
ADD twillio.py /usr/workspace/twillio.py

WORKDIR /usr/workspace/
CMD ["python", "monitor_sides.py"]