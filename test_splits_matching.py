import psycopg2
import sys
from splits_helper import generate_game_splits_context

def main():
    conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
    c = conn.cursor()
    
    test_cases = [
        # (gameid, date_str, sport_code, pick_text)
        ("20260606MLB00003", "2026-06-06", "MLB", "Amed Rosario (Yankees) OVER 1.5 [ Total Bases ]"),
        ("02008TEN01816496", "2026-06-06", "TEN", "Challenger Birmingham - Money Line - Arthur Fery ( -143 ) vs Yunchaokete Bu"),
        ("02020TEN01819402", "2026-06-06", "TEN", "WTA Birmingham - Money Line - Ashlyn Krueger ( -166 ) vs Nikola Bartunkova"),
    ]
    
    print("Running splits matching tests...")
    print("=" * 60)
    for gameid, date_str, sport_code, pick_text in test_cases:
        print(f"Testing pick: {pick_text}")
        filename = generate_game_splits_context(c, gameid, date_str, sport_code, pick_text)
        if filename:
            print(f"SUCCESS: Generated splits file 'todays_splits/{filename}'")
            # Print file contents
            with open(f"todays_splits/{filename}", "r") as f:
                content = f.read()
            print("--- Contents ---")
            print(content)
            print("----------------")
        else:
            print("FAILED: Could not match or generate splits context.")
        print("=" * 60)
        
    conn.close()

if __name__ == "__main__":
    main()
