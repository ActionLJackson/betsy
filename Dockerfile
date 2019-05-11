FROM joyzoursky/python-chromedriver:2.7-selenium

RUN pip install bs4 twilio

ADD monitor_sides.py /usr/workspace/monitor_sides.py
ADD monitor_totals.py /usr/workspace/monitor_totals.py
ADD monitor.py /usr/workspace/monitor.py
ADD test5.py /usr/workspace/test5.py
ADD twillio.py /usr/workspace/twillio.py

WORKDIR /usr/workspace/
CMD ["python", "monitor.py"]
