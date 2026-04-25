#!/usr/bin/env python3
import os
import re

# Regex to match the filename and capture the ID
# Added an optional 'p' in case some files are spelled 'raw_response_'
pattern = re.compile(r"raw_res(?:p)?onse_(\d+)\.json")
unique_ids = set()

# Walk through all directories and subdirectories
for root, dirs, files in os.walk('.'):
    for file in files:
        match = pattern.search(file)
        if match:
            unique_ids.add(match.group(1))

if not unique_ids:
    print("No matching files found.")
else:
    # Format the IDs into the SQL VALUES clause: (1), (2), (3)
    values_clause = ", ".join(f"({mid})" for mid in sorted(unique_ids))

    # Construct the final PostgreSQL query
    sql_query = f"INSERT INTO temp.picks (mid) VALUES {values_clause} ON CONFLICT DO NOTHING;"

    print(sql_query)
    
    # Save to a .sql file
    with open("insert_picks.sql", "w") as f:
        f.write(sql_query)
        
    print("\n[+] Successfully saved to insert_picks.sql")