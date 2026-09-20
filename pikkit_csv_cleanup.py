import os
import csv
import json
import tarfile
import tempfile
import shutil
import glob

def main():
    tar_path = os.path.expanduser("~/tmp/pikkit_response.tar.gz")
    if not os.path.exists(tar_path):
        print(f"Tar file {tar_path} not found.")
        return

    print(f"Extracting {tar_path} to temporary cache...")
    cache_dir = tempfile.mkdtemp()
    
    try:
        with tarfile.open(tar_path, "r:*") as tar:
            tar.extractall(path=cache_dir)
        print("Extraction complete.\n")
        
        # We will process all CSV files in the pikkit_splits folder
        csv_files = glob.glob("pikkit_splits/pikkit_*.csv")
        
        for csv_file in csv_files:
            print(f"Processing {csv_file}...")
            
            with open(csv_file, 'r') as f:
                reader = csv.reader(f)
                rows = list(reader)
                
            if not rows:
                print(f"  -> Skipping (empty file)")
                continue
                
            header = rows[0]
            
            # Ensure the first column is event_id, otherwise we can't look up the JSON
            if header[0] != 'event_id':
                print(f"  -> Skipping (first column is not 'event_id')")
                continue
                
            # Determine where to insert the new columns (right after road_points)
            if 'road_points' in header:
                insert_idx = header.index('road_points') + 1
            else:
                insert_idx = 6  # fallback index if road_points is somehow missing
                
            # Add headers if missing
            needs_header_insert = False
            if 'spread' not in header:
                header.insert(insert_idx, 'spread')
                header.insert(insert_idx + 1, 'total_line')
                header.insert(insert_idx + 2, 'moneyline')
                needs_header_insert = True
                
            updated_rows = [header]
            updated_count = 0
            
            for row in rows[1:]:
                if len(row) < 2:
                    continue
                    
                event_id = row[0]
                spread_line = 0
                total_line = 0
                moneyline_line = 0.0
                
                # Check for the JSON file in the extracted tar cache
                json_path = os.path.join(cache_dir, f"response_{event_id}.json")
                if os.path.exists(json_path):
                    try:
                        with open(json_path, 'r') as f:
                            event_data = json.load(f)
                            # Fallback to 'odds' array if 'closing_line' doesn't exist
                            closing_lines = event_data.get('closing_line') or event_data.get('odds') or []
                            for cl in closing_lines:
                                if cl.get("key") == "full":
                                    from pikkit_refresh_event import extract_pikkit_spread, extract_pikkit_total
                                    odds = cl.get("odds", {})
                                    sp_val = extract_pikkit_spread(odds.get("spread"))
                                    tot_val = extract_pikkit_total(odds.get("total"))
                                    spread_line = sp_val if sp_val is not None else 0
                                    total_line = tot_val if tot_val is not None else 0
                                    moneyline_line = odds.get("moneyline", {}).get("home", {}).get("odds") or ""
                                    break
                    except Exception as e:
                        print(f"  -> Error parsing JSON for {event_id}: {e}")
                
                # Insert or update the row with the new data
                if needs_header_insert and len(row) == len(header) - 3:
                    # CSV didn't have the columns previously, so we insert them
                    row.insert(insert_idx, spread_line)
                    row.insert(insert_idx + 1, total_line)
                    row.insert(insert_idx + 2, moneyline_line)
                    updated_count += 1
                elif len(row) == len(header):
                    # The columns already exist in the row, so we just overwrite/update them
                    row[insert_idx] = spread_line
                    row[insert_idx + 1] = total_line
                    row[insert_idx + 2] = moneyline_line
                    updated_count += 1
                else:
                    # Row length is mismatched, skip modification
                    pass
                    
                updated_rows.append(row)
                
            with open(csv_file, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerows(updated_rows)
                
            print(f"  -> Successfully updated {updated_count} rows in {csv_file}\n")
            
    finally:
        print("Cleaning up temporary cache...")
        shutil.rmtree(cache_dir, ignore_errors=True)
        print("Done!")

if __name__ == "__main__":
    main()
