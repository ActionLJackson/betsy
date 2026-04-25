#!/usr/bin/env python3
from subprocess import call
import argparse
import os

print((str(os.environ.get('SKIP'))))
if bool(int(os.environ.get('SKIP'))==1):
    print("true")
else:
    print("False")

parser = argparse.ArgumentParser(description='Process some args.')
parser.add_argument('--skip', action='store_false', help='switch for turning off getting detail', default=bool(os.environ.get('SKIP')==1))
args = parser.parse_args()
print_param = "print"
#call(["python3", "drop_data_thresh.py"])
if not args.skip:
    call(["python3", "monitor_sides.py",print_param])
    call(["python3", "monitor_totals.py",print_param])

call(["python3", "monitor_sides_thresh.py",print_param])
call(["python3", "monitor_totals_thresh.py",print_param])


