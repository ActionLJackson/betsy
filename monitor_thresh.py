from subprocess import call
import argparse

parser = argparse.ArgumentParser(description='Process some args.')
parser.add_argument('--skip', action='store_false', help='switch for turning off getting detail', default=True)
args = parser.parse_args()
#call(["python", "drop_data_thresh.py"])
if args.skip:
    call(["python", "monitor_sides.py", "print"])
    call(["python", "monitor_totals.py", "print"])
call(["python", "monitor_sides_thresh.py", "print"])
call(["python", "monitor_totals_thresh.py", "print"])

