#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import re
import time
import json
import hashlib
import argparse
import subprocess
from datetime import datetime, timezone, timedelta
import psycopg2

# Adjust path to import splits_helper
sys.path.append(os.path.dirname(os.path.realpath(__file__)))
from splits_helper import find_game_in_db, generate_game_splits_context

# Import Vertex AI SDK
try:
    import google.auth
    import vertexai
    from vertexai.generative_models import GenerativeModel
    HAS_VERTEX = True
except ImportError:
    HAS_VERTEX = False

# Mapping from sport code to Pikkit sport code
def get_pikkit_sport_code(sport_prefix):
    sport_prefix = sport_prefix.upper().strip()
    mapping = {
        "MLB": "mlb",
        "NBA": "nba",
        "NFL": "nfl",
        "CFB": "cfb",
        "CBB": "ncaam",
        "NHL": "nhl",
        "TEN": "tennis",
        "UFC": "ufc",
        "SOC": "soccer",
        "CBASE": "ncaabaseball"
    }
    return mapping.get(sport_prefix, "mlb")

# AI Layer to classify bet type
def classify_bet_type(pick_text):
    if not HAS_VERTEX:
        print("Vertex AI library not installed. Defaulting classification to heuristic check.")
        return run_heuristic_classification(pick_text)
        
    try:
        credentials, adc_project = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        project = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCP_PROJECT") or adc_project
        location = os.environ.get("GOOGLE_CLOUD_LOCATION") or "us-central1"
        vertexai.init(project=project, location=location, credentials=credentials)
        model = GenerativeModel("gemini-2.5-flash")
        
        prompt = f"""
Analyze the following sports betting pick text. Determine if it is a 'prop' (player prop, e.g., player points, hits, rebounds, bases, player touchdowns, game props) or a 'side_total' (standard match side or total, e.g., moneyline, game spread/runline, game total over/under).

Respond with ONLY a JSON object having the key "type" set to either "prop" or "side_total". Do not include any markdown formatting, code blocks, or comments outside the JSON.

Pick: {pick_text}
"""
        response = model.generate_content(prompt)
        text = response.text.strip()
        # Clean up any potential markdown code fence wrapping
        if text.startswith("```json"):
            text = text.split("```json")[1].split("```")[0].strip()
        elif text.startswith("```"):
            text = text.split("```")[1].split("```")[0].strip()
            
        data = json.loads(text)
        is_prop = (data.get("type") == "prop")
        print(f"AI classification outcome: {'PROP' if is_prop else 'SIDE/TOTAL'}")
        return is_prop
    except Exception as e:
        print(f"AI classification failed with error: {e}. Falling back to heuristic check.")
        return run_heuristic_classification(pick_text)

def run_heuristic_classification(pick_text):
    lower_pick = pick_text.lower()
    prop_keywords = [
        "over", "under", "total bases", "hits", "runs", "rebounds", "points", "goals", 
        "touchdowns", "to record", "player", "props", "prop", "over/under"
    ]
    side_total_keywords = ["-1.5", "+1.5", "moneyline", "spread", "runline", "ml", "total over", "total under"]
    if any(kw in lower_pick for kw in prop_keywords) and not any(kw in lower_pick for kw in side_total_keywords):
        return True
    return False

# Refresh betting split data
def refresh_betting_splits(sport_prefix, date_str):
    sport_upper = sport_prefix.upper().strip()
    print(f"\n--- Launching betting splits refresh for {sport_upper} (Date: {date_str}) ---")
    
    # 1. Pikkit refresh
    pikkit_sport = get_pikkit_sport_code(sport_upper)
    print(f"Fetching Pikkit splits for '{pikkit_sport}'...")
    subprocess.run([sys.executable, "pikkit_get_league.py", "--sport", pikkit_sport, "--today", "--import_db"])
    
    # 2. SBD refresh (MLB only)
    if sport_upper == "MLB":
        print("Fetching SportsBettingDime splits...")
        subprocess.run([sys.executable, "monitor_sbd_all.py"])
        
    # 3. DraftKings and Circa refresh
    if sport_upper in ["MLB", "NBA", "NFL", "NHL", "CFB", "CBB"]:
        print("Fetching DraftKings splits...")
        subprocess.run([sys.executable, "test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK", f"selenium/dk-{date_str}.all", "9222"])
        subprocess.run([sys.executable, "monitor_dk_all.py"])
        
        print("Fetching Circa splits...")
        subprocess.run([sys.executable, "test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=circa", f"selenium/circa-{date_str}.all", "9222"])
        subprocess.run([sys.executable, "monitor_circa_all.py"])
    elif sport_upper == "TEN":
        print("Fetching Tennis DraftKings splits...")
        subprocess.run([sys.executable, "monitor_dk_tennis.py", "print"])
    else:
        print("Fetching Other DraftKings splits...")
        subprocess.run([sys.executable, "test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK&view=all", f"selenium/dk-{date_str}.other", "9222"])
        subprocess.run([sys.executable, "monitor_dk_other.py", "print"])
    print("--- Betting splits refresh complete ---\n")

# Score parser helper
def extract_score_and_prediction(filepath):
    if not os.path.exists(filepath):
        return None, None
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read().strip()
            
        score_match = re.search(r'(\d+(?:\.\d+)?)\s*/\s*10', content)
        score = float(score_match.group(1)) if score_match else None
        
        if score is None:
            if "MAD_GOOD_BET" in content:
                score = 8.0
            elif "VERY_BAD_BET" in content:
                score = 2.0
            else:
                score = 5.0
        return score, content
    except Exception as e:
        print(f"Error parsing file {filepath}: {e}")
        return None, None

def clean_approval_files():
    for fpath in ["approval.md", "openai/approval.md", "gemini/approval.md", "claude/approval.md"]:
        if os.path.exists(fpath):
            try:
                os.remove(fpath)
            except Exception:
                pass

def main():
    parser = argparse.ArgumentParser(description="Match Betting Pipeline with AI Classification & Scoring")
    parser.add_argument("--pick", type=str, required=True, help="Pick text description")
    parser.add_argument("--expert", type=str, default="Unknown Expert", help="Handicapper expert name")
    parser.add_argument("--game-id", type=str, required=True, help="VSiN or DraftKings game ID")
    parser.add_argument("--date", type=str, default=datetime.now().strftime("%Y-%m-%d"), help="Game date (YYYY-MM-DD)")
    parser.add_argument("--sport", type=str, default=None, help="Sport abbreviation (e.g. MLB, NBA)")
    parser.add_argument("--force-refresh", action="store_true", help="Force a refresh of splits even if updated recently")
    args = parser.parse_args()

    # Determine sport code
    sport_code = args.sport
    if not sport_code:
        sport_code = "MAJOR"
        # Guess from game-id or pick text
        sport_md_map = ["CFB", "SOC", "TEN", "UFC", "NBA", "CBB", "NFL", "MLB", "NHL", "CBASE"]
        for code in sport_md_map:
            if code in args.game_id.upper() or code in args.pick.upper():
                sport_code = code
                break

    # Connect to DB
    try:
        conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
        conn.autocommit = True
        cur = conn.cursor()
    except Exception as e:
        print(f"Database connection failed: {e}")
        sys.exit(1)

    # 1. AI Classification Layer (Prop vs Side/Total)
    is_prop = classify_bet_type(args.pick)

    # 2. Check / Insert / Update temp.picks record
    composite = f"{args.game_id}{args.expert}{args.pick}"
    midd = hashlib.md5(composite.encode('utf-8')).hexdigest()
    mid_str = "".join(c for c in midd if c.isdigit())[:7]
    mid = int(mid_str)
    
    print(f"Generated Pick mid: {mid}")
    
    # Check if record exists
    cur.execute("SELECT mid FROM temp.picks WHERE mid = %s", (mid,))
    row = cur.fetchone()
    if row is None:
        print("Inserting new pick record in temp.picks...")
        cur.execute(
            "INSERT INTO temp.picks (mid, vsingameid, expert_name, pick_text, prop) VALUES (%s, %s, %s, %s, %s)",
            (mid, args.game_id, args.expert, args.pick, is_prop)
        )
    else:
        print("Pick record already exists in temp.picks. Updating properties...")
        cur.execute(
            "UPDATE temp.picks SET pick_text = COALESCE(pick_text, %s), prop = COALESCE(prop, %s) WHERE mid = %s",
            (args.pick, is_prop, mid)
        )

    # 3. Check modification timestamp for fuzzy matched game in sports.data
    game_row = find_game_in_db(cur, args.game_id, args.date, sport_code, args.pick)
    if game_row:
        game_db_id = game_row[0]
        cur.execute("SELECT modified_at FROM sports.data WHERE id = %s", (game_db_id,))
        mod_row = cur.fetchone()
        modified_at = mod_row[0] if mod_row else None
        
        should_refresh = True
        if modified_at and not args.force_refresh:
            # Check time diff
            now_tz = datetime.now(modified_at.tzinfo)
            diff_sec = (now_tz - modified_at).total_seconds()
            if diff_sec < 600: # 10 minutes
                should_refresh = False
                print(f"Splits for game (DB ID: {game_db_id}) were updated {diff_sec/60:.1f} minutes ago. Skipping refresh.")
        
        if should_refresh:
            refresh_betting_splits(sport_code, args.date)
    else:
        print(f"WARNING: No matching game found in sports.data for {args.game_id} ({args.pick}). Skipping split updates.")

    # 4. Generate game splits context file
    db_splits_file = generate_game_splits_context(cur, args.game_id, args.date, sport_code, args.pick)
    if not db_splits_file:
        print("WARNING: Could not generate game splits context. Scoring will fall back to general files.")
        db_splits_file = ""

    # 5. Execute AI Scoring (OpenAI, Gemini, Claude CLI scripts)
    clean_approval_files()
    
    print("\n--- Executing OpenAI evaluation... ---")
    openai_res = subprocess.run(["bash", "openai-business.sh", args.pick, str(mid), "", db_splits_file], cwd="openai/")
    
    print("\n--- Executing Gemini evaluation... ---")
    gemini_res = subprocess.run(["bash", "gemini3-free.sh", args.pick, str(mid), "", db_splits_file], cwd="gemini/")
    
    print("\n--- Executing Claude evaluation... ---")
    claude_res = subprocess.run(["bash", "claude-fable.sh", args.pick, str(mid), "", db_splits_file], cwd="claude/")
    
    # 6. Parse and record scores and prediction text in temp.picks
    openai_score, openai_text = extract_score_and_prediction("openai/approval.md")
    gemini_score, gemini_text = extract_score_and_prediction("gemini/approval.md")
    claude_score, claude_text = extract_score_and_prediction("claude/approval.md")
    
    print(f"\n--- Results Summary ---")
    print(f"OpenAI Score: {openai_score}")
    print(f"Gemini Score: {gemini_score}")
    print(f"Claude Score: {claude_score}")
    
    # Save back to database
    cur.execute(
        """
        UPDATE temp.picks 
        SET score_openai = COALESCE(%s, score_openai),
            prediction_openai_text = COALESCE(%s, prediction_openai_text),
            score_gemini = COALESCE(%s, score_gemini),
            prediction_gemini_text = COALESCE(%s, prediction_gemini_text),
            score_claude = COALESCE(%s, score_claude),
            prediction_claude_text = COALESCE(%s, prediction_claude_text)
        WHERE mid = %s
        """,
        (openai_score, openai_text, gemini_score, gemini_text, claude_score, claude_text, mid)
    )
    print("Database record successfully updated with AI scores and prediction texts.")

    # Clean up temp splits file if generated
    if db_splits_file:
        try:
            os.remove(os.path.join("todays_splits", db_splits_file))
            print(f"Cleaned up temporary splits file: {db_splits_file}")
        except Exception as e:
            print(f"Error removing temporary splits file: {e}")

if __name__ == "__main__":
    main()
