#!/usr/bin/env python3
import subprocess
from subprocess import call
#call(["./drop_data.py"])
#call(["./get_sharp_action3.py", "nfl", "ncaaf", "ncaab"])
# #call(["./monitor_sides_sharp_action.py", "mlb"])
# call(["./monitor_sides_sharp_action.py", "ncaab"])
# call(["./monitor_sides_sharp_action.py", "ncaaf"])
# call(["./monitor_sides_sharp_action.py", "nfl"])
#call(["./monitor_sides_sharp_action.py", "nhl"])
# call(["./monitor_sides.py"])
# call(["./monitor_sides_thresh.py"])
# #call(["./drop_data.py"])
# #call(["./monitor_totals_sharp_action.py", "mlb"])
# # call(["./monitor_totals_sharp_action.py", "nhl"])
# #call(["./monitor_totals_sharp_action.py", "nba"])
# # call(["./monitor_totals_sharp_action.py", "nfl"])
# # call(["./monitor_totals_sharp_action.py", "ncaaf"])
# call(["./monitor_totals.py"])
# call(["./monitor_totals_thresh.py"])
# call(["./get_rxforum.py"])

import argparse
import os
import sys
from datetime import datetime, timedelta
import time
from threading import Timer
import slack_sdk

def run_with_timeout(cmd, timeout_sec):
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    timer = Timer(timeout_sec, proc.kill)
    try:
        timer.start()
        stdout, stderr = proc.communicate()
    finally:
        timer.cancel()
    return proc.returncode, stdout, stderr

# Example usage:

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
parser.add_argument(
    '--first-run',
    '--first_run',
    dest='first_run',
    action='store_true',
    help='seed all games before the first analysis pass',
    default=first_run_env,
)
parser.add_argument('--refresh', action='store_true', help='switch for turning off getting detail', default=refresh_env)
args = parser.parse_args()
os.environ.setdefault("PYTHON_BIN", sys.executable)
print_param = ""
#call(["./drop_data_thresh.py"])
if args.first_run:
    print_param = "print"

call(["git", "stash"],                  stderr=subprocess.STDOUT)
call(["git", "checkout", "master2"],     stderr=subprocess.STDOUT)
call(["git", "pull"],                   stderr=subprocess.STDOUT)
call(["git", "stash", "pop"],           stderr=subprocess.STDOUT)
call(["./update_main_view.sh"])

if args.first_run:
    print("seeding all DraftKings games before pick analysis...\n")
    call([sys.executable, "monitor_dk_all.py", "print"])
    call([sys.executable, "monitor_dk_other.py", "print"])

# print("checking and refreshing pikkit session if needed...\n")
# call([sys.executable, "refresh_pikkit_session.py"])

print("get pikkit today\n")
call([sys.executable, "pikkit_get_today.py", "--import_db"])

print("get SportsBettingDime MLB splits\n")
call([sys.executable, "monitor_sbd_all.py"])

print("get PlayerProps.ai splits\n")
call([sys.executable, "update_playerprops_splits.py", "--days", "3"])

print("init picks...\n")
call([sys.executable, "monitor_dk_init_picks_ai.py", "print"])
print("monitor_sides\n")

call([sys.executable, "monitor_sides.py", print_param])
#call(["./monitor_dk_init.py",print_param])
#call(["./monitor_dk_insert.py"])
# print("monitor_total\n")
# call(["./monitor_totals.py",print_param])
# print("monitor_ml\n")
# call(["./monitor_ml.py",print_param])
#call(["./monitor_bk_mlb.py"]

# cmd = ['./monitor_circa_init_all_mlb.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_all killed due to timeout.")
# else:
#     print(stdout)

# #call(["./monitor_dk_all.py", "print"])

# #call(["./monitor_dk_init_all.py", "print"])

# #call(["./monitor_circa_init_all_nba.py", "print"])
# call(["./monitor_circa_all.py", "print"])
# # cmd = ['./monitor_circa_init_all_mlb.py', 'print']
# # returncode, stdout, stderr = run_with_timeout(cmd, 100)
# # if returncode is None:
# #     print("Process killed due to timeout.")
# # else:
# #     print(stdout)


# # cmd = ['./monitor_circa_init_all_cfb.py', 'print']
# # returncode, stdout, stderr = run_with_timeout(cmd, 100)
# # if returncode is None:
# #     print("Process killed due to timeout.")
# # else:
# #     print(stdout)


# # cmd = ['./monitor_circa_init_nfl.py', 'print']
# # returncode, stdout, stderr = run_with_timeout(cmd, 100)
# # if returncode is None:
# #     print("Process killed due to timeout.")
# # else:
# #     print(stdout)

# #call(["./monitor_circa_init_all_mlb.py", "print"])

# #call(["python3", "monitor_circa_init_cbb_yesterday.py, "print"])
# #call(["./monitor_dk_init_nfl.py", "print"])
# #call(["./monitor_dk_init_cfb.py", "print"])
# #call(["./monitor_dk_init_ncaaf.py"])
# #call(["./monitor_dk_init_ufc.py"])
# #call(["./monitor_dk_init_nhl.py", "print"])
# #call(["./monitor_dk_init_nba.py", "print"])
# #call(["./monitor_dk_init_wnba.py", "print"])
# #call(["./monitor_bk_nfl.py"])\
# #call(["./monitor_bk_ufc.py"])
# #call(["./monitor_bk_nba.py"])
# #call(["./monitor_bk_ncaaf.py"])
# #call(["./monitor_dk_init_all_convertable.py", "print"])
# #call(["./monitor_circa_init_all_convertible.py", "print"])
print("get dk_all\n")
cmd = ['./monitor_dk_all.py', 'print']
returncode, stdout, stderr = run_with_timeout(cmd, 100)
if returncode is None:
    print("Process dk_all killed due to timeout.")
else:
    print(stdout)

print("circa get all\n")
call(["./monitor_circa_all.py", "print"])
call(["./monitor_circa_wc2026.py", "print"])
call(["./monitor_dk_wc2026.py", "print"])
call(["./monitor_totals_strong.py",print_param, "--alert"])
call(["./monitor_sides_strong.py",print_param, "--alert"])

# print("get rx forum \n")
# call(["./get_rxforum.py"])
print("dk init picks again\n")
print("get dk all again\n")
cmd = ['./monitor_dk_all.py', 'print']
returncode, stdout, stderr = run_with_timeout(cmd, 100)
if returncode is None:
    print("Process dk_all killed due to timeout.")
else:
    print(stdout)
    
call(["./monitor_dk_init_picks_ai.py", "print"])

# # call(["./monitor_dk_insert_wc.py", "print"])
# # call(["./monitor_dk_insert_wc_w.py", "print"])

# cmd = ['./monitor_dk_insert_ten.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_ten killed due to timeout.")
# else:
#     print(stdout)

# cmd = ['./monitor_brocco_all.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_ten killed due to timeout.")
# else:
#     print(stdout)

#call(["./monitor_circa_init_all_mlb.py", "print"])

#call(["python3", "monitor_circa_init_cbb_yesterday.py, "print"])
#call(["./monitor_dk_init_nfl.py", "print"])
#call(["./monitor_dk_init_cfb.py", "print"])
#call(["./monitor_dk_init_ncaaf.py"])
#call(["./monitor_dk_init_ufc.py"])
#call(["./monitor_dk_init_nhl.py", "print"])
#call(["./monitor_dk_init_nba.py", "print"])
#call(["./monitor_dk_init_wnba.py", "print"])
#call(["./monitor_bk_nfl.py"])\
#call(["./monitor_bk_ufc.py"])
#call(["./monitor_bk_nba.py"])
#call(["./monitor_bk_ncaaf.py"])
#call(["./monitor_dk_init_all_convertable.py", "print"])
#call(["./monitor_circa_init_all_convertible.py", "print"])\]
# print("totals_strong\n")
# call(["./monitor_totals_strong.py",print_param])
# print("sides_strong\n")
# call(["./monitor_sides_strong.py",print_param])

# print "get rx again\n"
# call(["./get_rxforum.py"])

#call(["./monitor_dk_init_picks.py", "print"])
print("get dk all again\n")
cmd = ['./monitor_dk_all.py', 'print']
returncode, stdout, stderr = run_with_timeout(cmd, 100)
if returncode is None:
    print("Process dk_all killed due to timeout.")
else:
    print(stdout)


home_dir = os.path.expanduser("~")
err_log = os.path.join(home_dir, "run.log.error")
if os.path.exists(err_log):
    call(["gzip", "-f", "-k", "-S", ".md", "run.log.error"], cwd=home_dir)
    err_log_md = os.path.join(home_dir, "run.log.error.md")
    if os.path.exists(err_log_md):
        os.makedirs("todays_splits", exist_ok=True)
        call(["mv", err_log_md, "todays_splits/run.log.errors.md"])

# call(["./monitor_dk_insert_wc.py", "print"])
# call(["./monitor_dk_insert_wc_w.py", "print"])
# print "record tennis\n"
# cmd = ['./monitor_dk_insert_ten.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_ten killed due to timeout.")
# else:
#     print(stdout)

# print "record wbc\n"
# cmd = ['./monitor_dk_wbc.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_ten killed due to timeout.")
# else:
#     print(stdout)

# print "record cbase\n"
# cmd = ['./monitor_dk_cbase.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_ten killed due to timeout.")
# else:
#     print(stdout)


# cmd = ['./monitor_brocco_all.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_ten killed due to timeout.")
# else:
#     print(stdout)

#call(["./monitor_dk_insert_ten.py", "print"])
#call(["./monitor_dk_insert_cbase.py", "print"])
#call(["./monitor_dk_insert_fifaclub.py", "print"])
#call(["./monitor_dk_insert_wsoc.py", "print"])

# # call(["./monitor_dk_insert_olybm.py", "print"])
# # call(["./monitor_dk_insert_olybw.py", "print"])
# # call(["./monitor_dk_insert_olyvm.py", "print"])
# # call(["./monitor_dk_insert_olyvw.py", "print"])


times_of_interest = [
    (8, 45),   # 8:45 AM
    (11, 15),  # 11:15 AM
]
times_of_interest_jd = [
    (10,00),
    (10,15),
    (10,30),
    (10,45),
    (11,00),
    (11,30),
    (12,00),
    (12,30),
    (13,00),
    (13,30),    
    (13,00),    
    (14,15),
    (12,30),
    (14,45),
    (15,00),
    (15,15),
    (15,30),    
    (15,45),    
    (16,00),
    (16,15),
    (16,30),
    (16,45),
    (17,00),
    (17,15),    
    (17,30),
    (17,45),
    (18,00),
    (18,15),
    (18,30),
    (18,45),
    
]

times_of_interest_all_data = [ 
    (7,11)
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
        print("The current time within 10m of 8:45 AM, 11:15 AM")
        call(["./monitor_sides_strong.py", "print", "--alert"])
        call(["./monitor_totals_strong.py", "print", "--alert"])

# for interest_hour, interest_minute in times_of_interest_jd:
#     interest_time = time_to_datetime(interest_hour, interest_minute)
#     # Calculate difference in minutes
#     difference = (now - interest_time).total_seconds() / 60
#     if abs(difference) <= 10:
#         # Your if block here
#         print("The current time within 10 minutes of noon.. checking JD/Somich every 10 minutes")
#         call(["./monitor_jd.py"]) 
#         # if now.weekday() in [4, 5, 6]:
#         #     call(["./monitor_somich.py"])

for interest_hour, interest_minute in times_of_interest_all_data:
    interest_time = time_to_datetime(interest_hour, interest_minute)
    # Calculate difference in minutes
    difference = (now - interest_time).total_seconds() / 60
    if abs(difference) <= 10:
        # Your if block here
        print("The current time within 10 minutes of 7:11 AM.. checking all data and posting prior-day EOD summary")
        call(["./monitor_dk_other.py", "print"]) 
        
        # Check lock file to avoid double-posting the summary
        lock_file = ".last_eod_summary_sent"
        summary_date = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        already_sent = False
        if os.path.exists(lock_file):
            with open(lock_file, "r") as f:
                if f.read().strip() == summary_date:
                    already_sent = True
        
        if not already_sent:
            print(f"Running End-Of-Day Slack summary script for {summary_date}...")
            eod_returncode = call([sys.executable, "./post_eod_summary.py", "--date", summary_date])
            if eod_returncode == 0:
                with open(lock_file, "w") as f:
                    f.write(summary_date)
            else:
                print(f"End-Of-Day Slack summary failed with exit code {eod_returncode}; lock not written.")
