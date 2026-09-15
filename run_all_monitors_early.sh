#!/bin/bash
# A quick bash script to run the major monitor scripts locally

set -e

echo "=== Running DraftKings Monitor ==="
python3 monitor_dk_all.py print || true
python3 monitor_dk_tomorrow.py print || true
python3 monitor_dk_nfl.py print || true


echo "=== Running Circa Monitor ==="
python3 monitor_circa_all.py print || true
python3 monitor_circa_tomorrow.py print || true
python3 monitor_circa_other.py print || true
python3 monitor_circa_nfl.py print || true

echo "=== Running Bovada UFC / MMA Monitor ==="
python3 scrape_bovada_ufc.py || true

# Note: monitor_sbd_all.py does not accept a positional "print" argument,
# so we run it directly (which prints update status by default).
echo "=== Running SportsBettingDime Monitor ==="
python3 monitor_sbd_all.py --within-minutes 10080 || true
python3 mdconvert.py || true
