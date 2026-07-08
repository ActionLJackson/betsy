#!/usr/bin/env python3
import sys
import os
import json
import subprocess
import psycopg2
from slack_sdk.web import WebClient
from slack_sdk.socket_mode.builtin import SocketModeClient
from slack_sdk.socket_mode.response import SocketModeResponse

REPO_DIR = os.path.dirname(os.path.realpath(__file__))

def load_dotenv(path):
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, value)

# Load configuration tokens
load_dotenv(os.path.join(REPO_DIR, ".env"))
load_dotenv(os.path.join(REPO_DIR, ".env.local"))
load_dotenv(os.path.join(REPO_DIR, "env.txt"))

APP_TOKEN = os.getenv("SLACK_APP_TOKEN")
BOT_TOKEN = os.getenv("PICKALERTS_SLACK_TOKEN") or os.getenv("SLACK_BOT_TOKEN")

if not APP_TOKEN:
    print("Error: SLACK_APP_TOKEN is not set in environment or env.txt.")
    sys.exit(1)
if not BOT_TOKEN:
    print("Error: PICKALERTS_SLACK_TOKEN / SLACK_BOT_TOKEN is not set.")
    sys.exit(1)

# Initialize Slack Clients
web_client = WebClient(token=BOT_TOKEN)
socket_client = SocketModeClient(app_token=APP_TOKEN, web_client=web_client)

def db_connect():
    return psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")

def get_analysis_args(pick, mid, slack_msg_ts, gameid, sport_name):
    sport_upper = str(sport_name).upper()
    gameid_upper = str(gameid).upper()
    
    # 1. Resolve main sport md
    sport_md_map = {"CFB": "CFB.md", "SOC": "SOCCER.md", "TEN": "TEN.md", "UFC": "UFC.md"}
    sport_code = "MAJOR"
    for code in sport_md_map:
        if code in gameid_upper or code in sport_upper:
            sport_code = code
            break
            
    sport_md = sport_md_map.get(sport_code, "MAJOR.md")
    
    # 2. Check if a pikkit_*.md split file exists
    sport_slug = sport_name.lower().strip()
    if "ncaab" in sport_slug or "cbb" in sport_slug or "ncaam" in sport_slug:
        sport_slug = "ncaam"
    elif "ncaaf" in sport_slug or "cfb" in sport_slug:
        sport_slug = "ncaaf"
    elif "baseball" in sport_slug or "cbase" in sport_slug:
        sport_slug = "ncaabaseball"
        
    pikkit_md = f"pikkit_{sport_slug}.md"
    pikkit_path = os.path.join(REPO_DIR, "todays_splits", pikkit_md)
    
    args = [pick, str(mid), str(slack_msg_ts), sport_md]
    if os.path.exists(pikkit_path):
        args.append(pikkit_md)
    return args

def add_slack_reaction(channel, timestamp, name):
    try:
        web_client.reactions_add(channel=channel, name=name, timestamp=timestamp)
        print(f"Added reaction :{name}: to message {timestamp}")
    except Exception as e:
        print(f"Error adding reaction :{name}: {e}")

def remove_slack_reaction(channel, timestamp, name):
    try:
        web_client.reactions_remove(channel=channel, name=name, timestamp=timestamp)
        print(f"Removed reaction :{name}: from message {timestamp}")
    except Exception as e:
        print(f"Error removing reaction :{name}: {e}")

def process_event(client, req, resp):
    # Acknowledge the request immediately
    acknowledgment = SocketModeResponse(envelope_id=req.envelope_id)
    client.send_socket_mode_response(acknowledgment)

    if req.type != "interactive":
        return

    payload = req.payload
    if payload.get("type") != "block_actions":
        return

    actions = payload.get("actions", [])
    if not actions:
        return

    action = actions[0]
    action_id = action.get("action_id", "")
    value_str = action.get("value", "")
    
    try:
        value_data = json.loads(value_str)
    except Exception as e:
        print(f"Failed to parse action value JSON: {e}")
        return

    mid = value_data.get("mid")
    pick = value_data.get("pick")
    expert = value_data.get("expert")
    gameid = value_data.get("gameid")
    sport = value_data.get("sport", "MAJOR")
    
    channel_id = payload.get("container", {}).get("channel_id")
    message_ts = payload.get("container", {}).get("message_ts") or payload.get("message", {}).get("ts")
    
    if not mid or not message_ts or not channel_id:
        print(f"Missing crucial payload info (mid={mid}, ts={message_ts}, channel={channel_id})")
        return

    # Format timestamp to 6 decimals (Slack standard)
    try:
        message_ts = f"{float(message_ts):.6f}"
    except Exception:
        pass

    print(f"Received interactive action '{action_id}' for pick mid={mid} at ts {message_ts}")

    if "openai_analysis" in action_id or "gemini_analysis" in action_id or "claude_analysis" in action_id:
        if "openai" in action_id:
            script_dir = "openai"
            script_name = "openai-business.sh"
            model_label = "OpenAI"
        elif "gemini" in action_id:
            script_dir = "gemini"
            script_name = "gemini3-free.sh"
            model_label = "Gemini"
        else:
            script_dir = "claude"
            script_name = "claude-fable.sh"
            model_label = "Claude"
        
        args = get_analysis_args(pick, mid, message_ts, gameid, sport)
        cmd = ["bash", script_name] + args
        cwd_path = os.path.join(REPO_DIR, script_dir)
        
        print(f"Spawning background job: {cmd} in {cwd_path}")
        add_slack_reaction(channel_id, message_ts, "hourglass_flowing_sand")
        
        try:
            # Spawn the shell script in the background
            subprocess.Popen(cmd, cwd=cwd_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            print(f"Successfully launched background {model_label} analysis.")
        except Exception as e:
            print(f"Error spawning background analysis: {e}")
            remove_slack_reaction(channel_id, message_ts, "hourglass_flowing_sand")
            add_slack_reaction(channel_id, message_ts, "warning")
 
    elif "pass_game" in action_id:
        print(f"Marking pick mid={mid} as PASS in the database.")
        try:
            conn = db_connect()
            c = conn.cursor()
            c.execute(
                "UPDATE temp.picks SET score_openai = -99.0, score_gemini = -99.0, score_claude = -99.0 WHERE mid = %s",
                (int(mid),)
            )
            conn.commit()
            c.close()
            conn.close()
            print(f"Successfully marked mid={mid} as PASS in DB.")
            add_slack_reaction(channel_id, message_ts, "x")
        except Exception as e:
            print(f"Error updating DB for PASS: {e}")
            add_slack_reaction(channel_id, message_ts, "warning")

if __name__ == "__main__":
    print("Connecting Socket Mode client to Slack...")
    socket_client.socket_mode_request_listeners.append(process_event)
    socket_client.connect()
    print("Socket Mode Client is connected. Listening for events...")
    
    import time
    while True:
        try:
            time.sleep(1)
        except KeyboardInterrupt:
            print("Shutting down Socket Mode listener.")
            break
