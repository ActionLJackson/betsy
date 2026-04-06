import subprocess
from subprocess import call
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

import argparse
import os
from datetime import datetime, timedelta
import time
from threading import Timer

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
parser.add_argument('--first_run', action='store_true', help='switch for turning off getting detail', default=first_run_env)
parser.add_argument('--refresh', action='store_true', help='switch for turning off getting detail', default=refresh_env)
args = parser.parse_args()
print_param = ""
#call(["python", "drop_data_thresh.py"])
if args.first_run:
    print_param = "print"

call(["git", "stash"])
call(["git", "checkout", "master"])
call(["git", "pull"])
call(["git", "stash", "pop"])
call(["./update_main_view.sh"])
print "init picks...\n"
call(["python", "monitor_dk_init_picks.py", "print"])
print "monitor_sides\n"
call(["python", "monitor_sides.py",print_param])
#call(["python", "monitor_dk_init.py",print_param])
#call(["python", "monitor_dk_insert.py"])
print "monitor_total\m"
call(["python", "monitor_totals.py",print_param])
print "monitor_ml\m"
call(["python", "monitor_ml.py",print_param])
#call(["python", "monitor_bk_mlb.py"]
print "get dk_all\n"
cmd = ['python', 'monitor_dk_all.py', 'print']
returncode, stdout, stderr = run_with_timeout(cmd, 100)
if returncode is None:
    print("Process dk_all killed due to timeout.")
else:
    print(stdout)

#call(["python", "monitor_dk_all.py", "print"])

#call(["python", "monitor_dk_init_all.py", "print"])

#call(["python", "monitor_circa_init_all_nba.py", "print"])
print "circa get all\n"
call(["python", "monitor_circa_all.py", "print"])
# cmd = ['python', 'monitor_circa_init_all_mlb.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_all killed due to timeout.")
# else:
#     print(stdout)

# #call(["python", "monitor_dk_all.py", "print"])

# #call(["python", "monitor_dk_init_all.py", "print"])

# #call(["python", "monitor_circa_init_all_nba.py", "print"])
# call(["python", "monitor_circa_all.py", "print"])
# # cmd = ['python', 'monitor_circa_init_all_mlb.py', 'print']
# # returncode, stdout, stderr = run_with_timeout(cmd, 100)
# # if returncode is None:
# #     print("Process killed due to timeout.")
# # else:
# #     print(stdout)


# # cmd = ['python', 'monitor_circa_init_all_cfb.py', 'print']
# # returncode, stdout, stderr = run_with_timeout(cmd, 100)
# # if returncode is None:
# #     print("Process killed due to timeout.")
# # else:
# #     print(stdout)


# # cmd = ['python', 'monitor_circa_init_nfl.py', 'print']
# # returncode, stdout, stderr = run_with_timeout(cmd, 100)
# # if returncode is None:
# #     print("Process killed due to timeout.")
# # else:
# #     print(stdout)

# #call(["python", "monitor_circa_init_all_mlb.py", "print"])

# #call(["python", "monitor_circa_init_cbb_yesterday.py, "print"])
# #call(["python", "monitor_dk_init_nfl.py", "print"])
# #call(["python", "monitor_dk_init_cfb.py", "print"])
# #call(["python", "monitor_dk_init_ncaaf.py"])
# #call(["python", "monitor_dk_init_ufc.py"])
# #call(["python", "monitor_dk_init_nhl.py", "print"])
# #call(["python", "monitor_dk_init_nba.py", "print"])
# #call(["python", "monitor_dk_init_wnba.py", "print"])
# #call(["python", "monitor_bk_nfl.py"])\
# #call(["python", "monitor_bk_ufc.py"])
# #call(["python", "monitor_bk_nba.py"])
# #call(["python", "monitor_bk_ncaaf.py"])
# #call(["python", "monitor_dk_init_all_convertable.py", "print"])
# #call(["python", "monitor_circa_init_all_convertible.py", "print"])
# call(["python", "monitor_totals_strong.py",print_param])
# call(["python", "monitor_sides_strong.py",print_param])

print "get rx forum \n"
call(["python3", "get_rxforum.py"])
print "dk init picks again\n"
call(["python", "monitor_dk_init_picks.py", "print"])
print "get dk all again\n"
cmd = ['python', 'monitor_dk_all.py', 'print']
returncode, stdout, stderr = run_with_timeout(cmd, 100)
if returncode is None:
    print("Process dk_all killed due to timeout.")
else:
    print(stdout)
# # call(["python", "monitor_dk_insert_wc.py", "print"])
# # call(["python", "monitor_dk_insert_wc_w.py", "print"])

# cmd = ['python', 'monitor_dk_insert_ten.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_ten killed due to timeout.")
# else:
#     print(stdout)

# cmd = ['python', 'monitor_brocco_all.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_ten killed due to timeout.")
# else:
#     print(stdout)

#call(["python", "monitor_circa_init_all_mlb.py", "print"])

#call(["python", "monitor_circa_init_cbb_yesterday.py, "print"])
#call(["python", "monitor_dk_init_nfl.py", "print"])
#call(["python", "monitor_dk_init_cfb.py", "print"])
#call(["python", "monitor_dk_init_ncaaf.py"])
#call(["python", "monitor_dk_init_ufc.py"])
#call(["python", "monitor_dk_init_nhl.py", "print"])
#call(["python", "monitor_dk_init_nba.py", "print"])
#call(["python", "monitor_dk_init_wnba.py", "print"])
#call(["python", "monitor_bk_nfl.py"])\
#call(["python", "monitor_bk_ufc.py"])
#call(["python", "monitor_bk_nba.py"])
#call(["python", "monitor_bk_ncaaf.py"])
#call(["python", "monitor_dk_init_all_convertable.py", "print"])
#call(["python", "monitor_circa_init_all_convertible.py", "print"])\]
print "totals_strong\n"
call(["python", "monitor_totals_strong.py",print_param])
print "sides_strong\n"
call(["python", "monitor_sides_strong.py",print_param])

# print "get rx again\n"
# call(["python3", "get_rxforum.py"])

#call(["python", "monitor_dk_init_picks.py", "print"])
print "get dk all again\n"
cmd = ['python', 'monitor_dk_all.py', 'print']
returncode, stdout, stderr = run_with_timeout(cmd, 100)
if returncode is None:
    print("Process dk_all killed due to timeout.")
else:
    print(stdout)
# call(["python", "monitor_dk_insert_wc.py", "print"])
# call(["python", "monitor_dk_insert_wc_w.py", "print"])
print "record tennis\n"
cmd = ['python', 'monitor_dk_insert_ten.py', 'print']
returncode, stdout, stderr = run_with_timeout(cmd, 100)
if returncode is None:
    print("Process dk_ten killed due to timeout.")
else:
    print(stdout)

# print "record wbc\n"
# cmd = ['python', 'monitor_dk_wbc.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_ten killed due to timeout.")
# else:
#     print(stdout)

print "record cbase\n"
cmd = ['python', 'monitor_dk_cbase.py', 'print']
returncode, stdout, stderr = run_with_timeout(cmd, 100)
if returncode is None:
    print("Process dk_ten killed due to timeout.")
else:
    print(stdout)


# cmd = ['python', 'monitor_brocco_all.py', 'print']
# returncode, stdout, stderr = run_with_timeout(cmd, 100)
# if returncode is None:
#     print("Process dk_ten killed due to timeout.")
# else:
#     print(stdout)

#call(["python", "monitor_dk_insert_ten.py", "print"])
#call(["python", "monitor_dk_insert_cbase.py", "print"])
#call(["python", "monitor_dk_insert_fifaclub.py", "print"])
#call(["python", "monitor_dk_insert_wsoc.py", "print"])

# # call(["python", "monitor_dk_insert_olybm.py", "print"])
# # call(["python", "monitor_dk_insert_olybw.py", "print"])
# # call(["python", "monitor_dk_insert_olyvm.py", "print"])
# # call(["python", "monitor_dk_insert_olyvw.py", "print"])


times_of_interest = [
    (8, 45),   # 8:45 AM
    (11, 15),  # 11:15 AM
]
times_of_interest_jd = [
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
    (23,45),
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
        call(["python", "monitor_sides_strong.py", "print"])
        call(["python", "monitor_totals_strong.py", "print"])

for interest_hour, interest_minute in times_of_interest_jd:
    interest_time = time_to_datetime(interest_hour, interest_minute)
    # Calculate difference in minutes
    difference = (now - interest_time).total_seconds() / 60
    if abs(difference) <= 10:
        # Your if block here
        print("The current time within 10 minutes of noon.. checking JD every 10 minutes")
        call(["python3", "monitor_jd.py", "print"], cwd="gemini/") 

for interest_hour, interest_minute in times_of_interest_all_data:
    interest_time = time_to_datetime(interest_hour, interest_minute)
    # Calculate difference in minutes
    difference = (now - interest_time).total_seconds() / 60
    if abs(difference) <= 10:
        # Your if block here
        print("The current time within 10 minutes of 11:45 PM.. checking all data")
        call(["python3", "monitor_dk_other.py", "print"], cwd="gemini/") 
# times_of_interest = [
#     (16, 15),   # 8:45 AM
#     (17, 15),  # 5:15 AM
#     (18, 45),  # 6:45 PM
#     (19, 45),   # 7:45 PM
#     (20, 45),   # 8:45 PM
#     (21, 45),   #  9:45 PM
#     (22, 45)  # 10:45 PM
# ]

# for interest_hour, interest_minute in times_of_interest_nba:
#     interest_time = time_to_datetime(interest_hour, interest_minute)
#     # Calculate difference in minutes
#     difference = (now - interest_time).total_seconds() / 60
#     if abs(difference) <= 10:
#         # Your if block here
#         print("The current time within 10m of expected time for nba summer")
#         call(["python", "monitor_dk_insert_nbasummer.py", "print"])
#         break
#     else:
#         print("The current time is not one of the specified times.")
