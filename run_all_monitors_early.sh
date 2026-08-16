#!/bin/bash
# A quick bash script to run the major monitor scripts locally

set -e

echo "=== Running DraftKings Monitor ==="
python3 monitor_dk_all.py print
python3 monitor_dk_tomorrow.py print


echo "=== Running Circa Monitor ==="
python3 monitor_circa_all.py print
python3 monitor_circa_tomorrow.py print
python3 monitor_circa_other.py print

echo "=== Running Bovada UFC / MMA Monitor ==="
python3 scrape_bovada_ufc.py || true

# Note: monitor_sbd_all.py does not accept a positional "print" argument,
# so we run it directly (which prints update status by default).
echo "=== Running SportsBettingDime Monitor ==="
python3 monitor_sbd_all.py --within-minutes 3000
python3 mdconvert.py
