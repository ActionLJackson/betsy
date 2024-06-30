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

# Define the time window (10 minutes)
# Define the times of interest
times_of_interest = [
    "08:45:00",  # 8:45 AM
    "11:45:00",  # 11:45 AM
    "14:45:00"   # 2:45 PM
]

# Convert times of interest to datetime objects for today's date
now = datetime.now()
times_of_interest = [datetime.strptime(time_str, "%H:%M:%S").replace(year=now.year, month=now.month, day=now.day) for time_str in times_of_interest]

# Define the time window (10 minutes)
time_window = timedelta(minutes=10)

# Get current time
current_time = now.time()

# Function to calculate absolute difference between times in Python 2.7
def abs_timedelta(td):
    return td if td >= timedelta(0) else -td

# Check if the current time is within 10 minutes of any of the times of interest
for interest_time in times_of_interest:
    datetime_current = datetime.combine(now.date(), current_time)
    difference = abs_timedelta(datetime_current - interest_time)
    if difference <= time_window:
        # Your if block here
        print("The current time with in 10m of 8:45 AM, 11:45 AM, or 2:45 PM.")
        call(["python", "monitor_dk_insert_wc.py", "print"])
        call(["python", "monitor_dk_insert_ten.py", "print"])
        break
else:
    print("The current time is not one of the specified times.")




