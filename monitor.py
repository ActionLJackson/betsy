from subprocess import call
from datetime import datetime, timedelta
import requests
from bs4 import BeautifulSoup
from datetime import datetime

import pickle
import time
import gzip
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.common.exceptions import TimeoutException
import os
import sys
from subprocess import call
import argparse
import os


# URL of the ESPN NBA Summer League schedule page
url = "https://www.espn.com/nba-summer-league/schedule"

chrome_options = Options()
chrome_options.add_argument('--no-sandbox')
chrome_options.add_argument('--window-size=1420,1080')
chrome_options.add_argument('--headless')
chrome_options.add_argument('--disable-gpu')
chrome_options.add_argument("--headless")
#chrome_options.add_argument("--window-size=1920x1080")
chrome_options.add_argument("user-data-dir=selenium") 
driver = webdriver.Chrome(chrome_options=chrome_options)

filename = "selenium/nba_summer.html.gz"

if len(sys.argv) > 1:
    argument = sys.argv[1]
    if argument == 'get':
        driver.get(url)
        time.sleep(10)
    
        with gzip.open(filename, 'w') as f:
            f.write(driver.page_source.encode('utf-8'))

        f.close()
        driver.quit()


# Fetch the page content
with gzip.open(filename) as fp:
        soup = BeautifulSoup(fp, "html.parser")

# Find today's date
today_date = datetime.now().strftime('%Y-%m-%d')

# Find all todays game rows only
todays_game_rows = soup.find_all('div', class_="ScheduleTables")
game_rows = todays_game_rows[0].find_all('tr', class_='Table__TR Table__TR--sm Table__even')

# Initialize list to store start times for today
today_start_times = []

first_date = soup.find_all('div', class_='Table__Title')
#print "ho wmany sould be 7:", len(first_date)

splits = first_date[0].text.strip()
parsed_date = datetime.strptime(splits , "%A, %B %d, %Y")
#game_date_obj = datetime.strptime(splits[1], '%a, %b %d')
game_date_str = parsed_date.strftime('%Y-%m-%d')

#print "todays date: ", game_date_str, " and today is: ", today_date

# Loop through each game row
for row in game_rows:
    # Find the date and time of the game
   
    time_str = row.find('td', class_='date__col Table__TD').text.strip()

    # # Parse the date and time string
    # game_date, game_time = date_time_str.split(', ')
    # game_date_obj = datetime.strptime(game_date, '%a, %b %d')
    # game_date_str = game_date_obj.strftime('%Y-%m-%d')

    # Check if the game is scheduled for today
    if game_date_str == today_date:
        today_start_times.append(time_str)


# Initialize an empty list to store the converted times
times_of_interest_nba = []

# Define a function to convert time string to tuple (hour, minute) in 24-hour format
def convert_time(time_str):
    # Parse the time string into a datetime object using strptime
    parsed_time = datetime.strptime(time_str, "%I:%M %p")
    
    # Extract hour and minute from the parsed datetime object
    hour = parsed_time.strftime("%H")
    minute = parsed_time.strftime("%M")
    
    # Return hour and minute as integers
    return (int(hour), int(minute))

# Convert each time string in times_list and append to times_of_interest
for time_str in today_start_times:
    converted_time = convert_time(time_str)
    times_of_interest_nba.append(converted_time)


try:
    first_run_env = bool(int(os.environ.get('FIRST_RUN'))==1)
    refresh_env = bool(int(os.environ.get('REFRESH'))==1)
except:
    first_run_env = False
    refresh_env = False

parser = argparse.ArgumentParser(description='Process some args.')
parser.add_argument('--first_run', action='store_true', help='switch for turning off getting detail', default=first_run_env)
parser.add_argument('--refresh', action='store_true', help='switch for turning off getting detail', default=refresh_env)
args = parser.parse_args()
print_param = ""
#call(["python", "drop_data_thresh.py"])
if args.first_run or args.refresh:
    print_param = "print"


call(["git", "pull"])

call(["python", "monitor_sides.py",print_param])
#call(["python", "monitor_dk_init.py",print_param])
#call(["python", "monitor_dk_insert.py"])
call(["python", "monitor_totals.py",print_param])
call(["python", "monitor_ml.py",print_param])
#call(["python", "monitor_bk_mlb.py"])
call(["python", "monitor_dk_init_mlb.py", "print"])
#call(["python", "monitor_dk_init_cbb.py"])
#call(["python", "monitor_dk_init_nfl.py"])
#call(["python", "monitor_dk_init_cfb.py"])
# call(["python", "monitor_dk_init_ncaaf.py"])
# call(["python", "monitor_dk_init_ufc.py"])
#call(["python", "monitor_dk_init_nhl.py"])
#call(["python", "monitor_dk_init_nba.py"])
call(["python", "monitor_dk_init_wnba.py"])
#call(["python", "monitor_bk_nfl.py"])
#call(["python", "monitor_bk_ufc.py"])
#call(["python", "monitor_bk_nba.py"])
#call(["python", "monitor_bk_ncaaf.py"])
call(["python", "monitor_totals_strong.py",print_param])
call(["python", "monitor_sides_strong.py",print_param])

call(["python", "get_rxforum.py"])

times_of_interest = [
    (8, 45),   # 8:45 AM
    (11, 45),  # 11:45 AM
    (12, 45),  # 12:45 PM
    (14, 45)   # 2:45 PM
]

# Get current datetime
now = datetime.now()

# Function to convert time tuple to datetime object for today's date
def time_to_datetime(hour, minute):
    return datetime(now.year, now.month, now.day, hour, minute)

# Define the time window (10 minutes)
time_window = timedelta(minutes=10)

# Get current time as tuple of (hour, minute)
current_hour = now.hour
current_minute = now.minute

# Check if the current time is within 10 minutes of any of the times of interest
for interest_hour, interest_minute in times_of_interest:
    interest_time = time_to_datetime(interest_hour, interest_minute)
    # Calculate difference in minutes
    difference = (now - interest_time).total_seconds() / 60
    if abs(difference) <= 10:
        # Your if block here
        print("The current time within 10m of 8:45 AM, 11:45 AM, 12:45PM, 2:45 PM.")
        call(["python", "monitor_dk_insert_wc.py", "print"])
        call(["python", "monitor_dk_insert_ten.py", "print"])
        call(["python", "monitor_dk_insert_nbasummer.py", "print"])
        break


# times_of_interest = [
#     (16, 15),   # 8:45 AM
#     (17, 15),  # 5:15 AM
#     (18, 45),  # 6:45 PM
#     (19, 45),   # 7:45 PM
#     (20, 45),   # 8:45 PM
#     (21, 45),   #  9:45 PM
#     (22, 45)  # 10:45 PM
# ]

for interest_hour, interest_minute in times_of_interest_nba:
    interest_time = time_to_datetime(interest_hour, interest_minute)
    # Calculate difference in minutes
    difference = (now - interest_time).total_seconds() / 60
    if abs(difference) <= 10:
        # Your if block here
        print("The current time within 10m of expected time for nba summer")
        call(["python", "monitor_dk_insert_nbasummer.py", "print"])
        break
    else:
        print("The current time is not one of the specified times.")

    



