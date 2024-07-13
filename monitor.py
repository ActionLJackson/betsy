from subprocess import call
from datetime import datetime, timedelta
#call(["python", "drop_data.py"])
#call(["python", "get_sharp_action3.py", "nfl", "ncaaf", "ncaab"])
# #call(["python", "monitor_sides_sharp_action.py", "mlb"])
# call(["python", "monitor_sides_sharp_action.py", "ncaab"])
# call(["python", "monitor_sides_sharp_action.py", "ncaaf"])
# call(["python", "monitor_sides_sharp_action.py", "nfl"])
#call(["python", "monitor_sides_sharp_action.py", "nhl"])
# call(["python", "monitor_sides.py"])
# call(["python", "monitor_sides_thresh.py"])
# #call(["python", "drop_data.py"])
# #call(["python", "monitor_totals_sharp_action.py", "mlb"])
# # call(["python", "monitor_totals_sharp_action.py", "nhl"])
# #call(["python", "monitor_totals_sharp_action.py", "nba"])
# # call(["python", "monitor_totals_sharp_action.py", "nfl"])
# # call(["python", "monitor_totals_sharp_action.py", "ncaaf"])
# call(["python", "monitor_totals.py"])
# call(["python", "monitor_totals_thresh.py"])
# call(["python", "get_rxforum.py"])

from subprocess import call
import argparse
import os


try:
    first_run_env = bool(int(os.environ.get('FIRST_RUN'))==1)
    refresh_env = bool(int(os.environ.get('REFRESH'))==1)
except:
    first_run_env = False
    refresh_env = False



#print str(os.environ.get('FIRST_RUN'))
# if first_run_env:
#     print "true"
# else:
#     print "False"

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


times_of_interest = [
    (16, 15),   # 8:45 AM
    (17, 15),  # 5:15 AM
    (18, 45),  # 6:45 PM
    (19, 45),   # 7:45 PM
    (20, 45),   # 8:45 PM
    (21, 45),   #  9:45 PM
    (22, 45)  # 10:45 PM
]

for interest_hour, interest_minute in times_of_interest:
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

    



