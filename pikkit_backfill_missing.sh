#!/bin/bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/betsy_venv_python.sh"
set -e

# Change directory to the repository root
cd "$(dirname "$0")"

# Activate virtualenv if present
if [ -d ".venv" ]; then
    source .venv/bin/activate
fi

# echo "========================================================="
# echo "🏈 2. Deep College Football (NCAAFB) Backfill"
# echo "========================================================="
# python3 pikkit_get_league.py --sport ncaafb --start_date 2024-08-24 --end_date 2025-01-20 --append --clean --delay 10.0
# python3 pikkit_get_league.py --sport ncaafb --start_date 2025-08-23 --end_date 2026-01-19 --append --clean --delay 10.0
# 1. 2024–2025 Season (CBB, CFB Bowl Season, NBA, NHL, Tennis, Soccer)
"$PYTHON_BIN" pikkit_get_all.py --start_date 2024-01-04 --end_date 2025-04-10 --append --refresh_events

# # 2. 2025–2026 Season (CFB, CBB, NBA, NHL, Tennis, Soccer)
# python3 pikkit_get_all.py --start_date 2025-08-20 --end_date 2026-01-01 --append --refresh_events

# 3. 2026 Spring/Summer (Tennis, Soccer, MLB, WNBA)
"$PYTHON_BIN" pikkit_get_all.py --start_date 2026-02-08 --end_date 2026-08-25 --append --refresh_events

# 4. Ingest downloaded CSVs & JSONs into Postgres
"$PYTHON_BIN" importers/import_pikkit_csvs.py
"$PYTHON_BIN" importers/import_pikkit_raw_json.py
