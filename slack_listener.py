#!/usr/bin/env python3
import logging
logging.basicConfig(level=logging.DEBUG)
import sys
import os
import json
import subprocess
import psycopg2
from slack_sdk.web import WebClient
from slack_sdk.socket_mode.builtin import SocketModeClient
from slack_sdk.socket_mode.response import SocketModeResponse
import time
import glob
import re
import datetime

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
ANALYSIS_PROVIDERS = {
    "openai": {
        "script_dir": "openai",
        "script_name": "openai-business.sh",
        "label": "OpenAI",
    },
    "gemini": {
        "script_dir": "gemini",
        "script_name": "gemini3-free.sh",
        "label": "Gemini",
    },
    "claude": {
        "script_dir": "claude",
        "script_name": "claude-fable.sh",
        "label": "Claude",
    },
}

def discover_antigravity_credentials():
    # Attempt to locate active language server process and extract its port/token.
    try:
        ps_out = subprocess.check_output(["ps", "aux"]).decode("utf-8")
    except Exception as e:
        logging.warning(f"Failed to check running processes: {e}")
        return None, None

    target_line = None
    for line in ps_out.splitlines():
        if "language_server_macos_arm" in line and "file_Users_joe_git_betsy" in line:
            target_line = line
            break

    if not target_line:
        logging.warning("Could not locate active Antigravity language server for betsy workspace.")
        return None, None

    # Extract PID
    parts = target_line.split()
    if len(parts) < 2:
        return None, None
    pid = parts[1]

    # Extract CSRF token
    csrf_match = re.search(r"--csrf_token\s+([a-zA-Z0-9-]+)", target_line)
    csrf_token = csrf_match.group(1) if csrf_match else None

    # Extract port by listing open ports on the process
    grpc_port = None
    try:
        lsof_out = subprocess.check_output(["lsof", "-i", "-P", "-n", "-p", pid]).decode("utf-8")
        ports = []
        for line in lsof_out.splitlines():
            if "LISTEN" in line:
                port_match = re.search(r":(\d+)\s+\(LISTEN\)", line)
                if port_match:
                    ports.append(int(port_match.group(1)))
        if ports:
            ext_port_match = re.search(r"--extension_server_port\s+(\d+)", target_line)
            https_port_match = re.search(r"--https_server_port\s+(\d+)", target_line)
            
            ext_port = int(ext_port_match.group(1)) if ext_port_match else None
            https_port = int(https_port_match.group(1)) if https_port_match else None
            
            for p in ports:
                if p != ext_port and p != https_port and p != 55361 and p != 55320:
                    grpc_port = p
                    break
            
            if not grpc_port:
                ports.sort()
                grpc_port = ports[-1]
    except Exception as e:
        logging.warning(f"Failed to run lsof: {e}")

    return csrf_token, grpc_port

# Auto-inject Antigravity environment variables if they are not already set
if not os.getenv("ANTIGRAVITY_LS_ADDRESS") or not os.getenv("ANTIGRAVITY_CSRF_TOKEN"):
    csrf, port = discover_antigravity_credentials()
    if csrf and port:
        os.environ.setdefault("ANTIGRAVITY_LS_ADDRESS", f"localhost:{port}")
        os.environ.setdefault("ANTIGRAVITY_CSRF_TOKEN", csrf)
        print(f"Auto-configured Antigravity context: LS_ADDRESS=localhost:{port}, CSRF_TOKEN={csrf}")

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

def get_analysis_args(pick, mid, slack_msg_ts, gameid, sport_name, minimal_file=None):
    if minimal_file:
        return [pick, str(mid), str(slack_msg_ts), minimal_file]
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

def check_and_update_ratelimit(sport_code, timeout_sec=300):
    marker_file = os.path.join(REPO_DIR, f".last_{sport_code}_update")
    current_time = time.time()
    last_update = 0
    if os.path.exists(marker_file):
        last_update = os.path.getmtime(marker_file)
    if (current_time - last_update) > timeout_sec:
        with open(marker_file, "w") as f:
            f.write(str(current_time))
        return True
    return False

def refresh_splits_for_game(gameid, sport_name):
    gameid_upper = str(gameid).upper()
    sport_upper = str(sport_name).upper()
    sport_code = None
    if "TEN" in gameid_upper or "TENNIS" in sport_upper:
        sport_code = "TEN"
    elif "CFB" in gameid_upper or "CFB" in sport_upper:
        sport_code = "CFB"
    elif "SOC" in gameid_upper or "SOC" in sport_upper or "EPL" in gameid_upper or "UCL" in gameid_upper:
        sport_code = "SOC"
    elif "UFC" in gameid_upper or "UFC" in sport_upper:
        sport_code = "UFC"
    elif "NBA" in gameid_upper or "NBA" in sport_upper:
        sport_code = "nba"
    elif "CBB" in gameid_upper or "CBB" in sport_upper or "NCAAM" in sport_upper:
        sport_code = "cbb"
    elif "NFL" in gameid_upper or "NFL" in sport_upper:
        sport_code = "nfl"
    elif "MLB" in gameid_upper or "MLB" in sport_upper:
        sport_code = "mlb"
    elif "NHL" in gameid_upper or "NHL" in sport_upper:
        sport_code = "nhl"
    elif "CBASE" in gameid_upper or "NCAABASEBALL" in sport_upper:
        sport_code = "ncaabaseball"
        
    if not sport_code:
        sport_code = "MAJOR"
        
    print(f"Resolving refresh for sport_code={sport_code}")
    strdate = datetime.datetime.now().strftime("%Y%m%d")
    filename = os.path.join(REPO_DIR, "selenium", f"dk-{strdate}.splits")
    did_refresh = False
    
    if sport_code == "TEN":
        if check_and_update_ratelimit("TEN"):
            subprocess.run([sys.executable, "./monitor_dk_tennis.py", "print"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./pikkit_get_league.py", "--sport", "tennis", "--today"], cwd=REPO_DIR)
            did_refresh = True
    elif sport_code == "CFB":
        pass
    elif sport_code == "SOC":
        if check_and_update_ratelimit("SOC"):
            subprocess.run([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK&sport=SOC&league=40253", filename], cwd=REPO_DIR)
            subprocess.run(["cp", filename + ".html", os.path.join(REPO_DIR, "todays_splits/SOC.EPL.html")], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK&sport=SOC&league=40817", filename], cwd=REPO_DIR)
            subprocess.run(["cp", filename + ".html", os.path.join(REPO_DIR, "todays_splits/SOC.UCL.html")], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK&sport=SOC&league=209533", filename], cwd=REPO_DIR)
            subprocess.run(["cp", filename + ".html", os.path.join(REPO_DIR, "todays_splits/SOC.WC.html")], cwd=REPO_DIR)
            did_refresh = True
    elif sport_code == "UFC":
        if check_and_update_ratelimit("UFC"):
            subprocess.run([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK&sport=UFC", filename], cwd=REPO_DIR)
            subprocess.run(["cp", filename + ".html", os.path.join(REPO_DIR, "todays_splits/UFC.splits.html")], cwd=REPO_DIR)
            did_refresh = True
    elif sport_code == "nba":
        if check_and_update_ratelimit("nba"):
            subprocess.run([sys.executable, "./pikkit_get_league.py", "--sport", "nba", "--today"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./monitor_dk_all.py", "print"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./monitor_circa_all.py", "print"], cwd=REPO_DIR)
            did_refresh = True
    elif sport_code == "cbb":
        if check_and_update_ratelimit("cbb"):
            subprocess.run([sys.executable, "./pikkit_get_league.py", "--sport", "ncaam", "--today"], cwd=REPO_DIR)
            did_refresh = True
    elif sport_code == "nfl":
        if check_and_update_ratelimit("nfl"):
            subprocess.run([sys.executable, "./pikkit_get_league.py", "--sport", "nfl", "--today"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./monitor_dk_all.py", "print"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./monitor_circa_all.py", "print"], cwd=REPO_DIR)
            did_refresh = True
    elif sport_code == "mlb":
        if check_and_update_ratelimit("mlb"):
            subprocess.run([sys.executable, "./pikkit_get_league.py", "--sport", "mlb", "--today"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./monitor_dk_all.py", "print"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./monitor_circa_all.py", "print"], cwd=REPO_DIR)
            did_refresh = True
    elif sport_code == "nhl":
        if check_and_update_ratelimit("nhl"):
            subprocess.run([sys.executable, "./pikkit_get_league.py", "--sport", "nhl", "--today"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./monitor_dk_all.py", "print"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./monitor_circa_all.py", "print"], cwd=REPO_DIR)
            did_refresh = True
    elif sport_code == "ncaabaseball":
        if check_and_update_ratelimit("ncaabaseball"):
            subprocess.run([sys.executable, "./pikkit_get_league.py", "--sport", "ncaabaseball", "--today"], cwd=REPO_DIR)
            did_refresh = True
    elif sport_code == "MAJOR":
        if check_and_update_ratelimit("MAJOR"):
            subprocess.run([sys.executable, "./monitor_dk_all.py", "print"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./monitor_circa_all.py", "print"], cwd=REPO_DIR)
            did_refresh = True
            
    if did_refresh:
        try:
            subprocess.run([sys.executable, "./mdconvert.py"], cwd=REPO_DIR)
            print("Successfully refreshed splits and ran mdconvert.")
        except Exception as e:
            print(f"Error running mdconvert.py: {e}")

def create_minimal_md_for_game(pick_text, gameid, sport_name, mid):
    cleaned = re.sub(r'[-+]\d+(\.\d+)?', '', pick_text)
    cleaned = re.sub(r'\b(Over|Under|O/U)\b.*', '', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\b(vs|at|@)\b', ' ', cleaned, flags=re.IGNORECASE)
    words = [w.strip() for w in cleaned.split() if w.strip()]
    
    splits_dir = os.path.join(REPO_DIR, "todays_splits")
    md_files = glob.glob(os.path.join(splits_dir, "*.md"))
    minimal_blocks = []
    
    for fpath in md_files:
        if "game_splits_" in fpath:
            continue
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except Exception:
            continue
            
        for i, line in enumerate(lines):
            if not line.strip().startswith("|"):
                continue
            matched = False
            for w in words:
                if len(w) > 2 and w.lower() in line.lower():
                    matched = True
                    break
            if matched:
                header_line = None
                sep_line = None
                for j in range(i - 1, -1, -1):
                    l = lines[j].strip()
                    if not l.startswith("|"):
                        break
                    if "---" in l:
                        sep_line = l
                    elif "Handle" in l or "Spread" in l or "Money" in l or "Tickets" in l:
                        header_line = l
                        break
                        
                other_line = None
                if "↺" in line:
                    if i + 1 < len(lines) and lines[i+1].strip().startswith("|"):
                        other_line = lines[i+1].strip()
                else:
                    if i - 1 >= 0 and lines[i-1].strip().startswith("|") and "---" not in lines[i-1] and "Handle" not in lines[i-1]:
                        other_line = lines[i-1].strip()
                        
                if header_line and sep_line:
                    block = f"### Splits from {os.path.basename(fpath)}\n\n"
                    block += f"{header_line}\n"
                    block += f"{sep_line}\n"
                    if other_line and "↺" not in line:
                        block += f"{other_line}\n"
                    block += f"{line.strip()}\n"
                    if other_line and "↺" in line:
                        block += f"{other_line}\n"
                    block += "\n"
                    minimal_blocks.append(block)
                    break
                    
    if minimal_blocks:
        output_content = f"## Betting Splits for Matchup\n**Pick:** {pick_text} | **Game ID:** {gameid}\n\n" + "\n".join(minimal_blocks)
        minimal_filename = f"game_splits_{mid}.md"
        minimal_path = os.path.join(splits_dir, minimal_filename)
        with open(minimal_path, "w", encoding="utf-8") as f:
            f.write(output_content)
        print(f"Created minimal markdown splits file for game {mid}: {minimal_path}")
        return minimal_filename
    return None

def create_displayed_splits_md_for_game(pick_text, gameid, sport_name, mid, displayed_splits):
    if not displayed_splits:
        return None

    safe_mid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(mid or "alert"))
    splits_dir = os.path.join(REPO_DIR, "todays_splits")
    os.makedirs(splits_dir, exist_ok=True)
    minimal_filename = f"game_splits_{safe_mid}_displayed.md"
    minimal_path = os.path.join(splits_dir, minimal_filename)
    content = (
        "## Displayed Betting Splits for Alert\n\n"
        f"**Pick:** {pick_text}\n"
        f"**Game ID:** {gameid}\n"
        f"**Sport:** {sport_name}\n\n"
        "```text\n"
        f"{displayed_splits.strip()}\n"
        "```\n"
    )
    with open(minimal_path, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"Created displayed markdown splits file for game {mid}: {minimal_path}")
    return minimal_filename

def selected_analysis_providers(action_id, value_data):
    if "all_models_analysis" in action_id or value_data.get("model") == "all":
        return ["openai", "gemini", "claude"]
    if "openai_analysis" in action_id:
        return ["openai"]
    if "gemini_analysis" in action_id:
        return ["gemini"]
    if "claude_analysis" in action_id:
        return ["claude"]
    return []

def launch_analysis_provider(provider_key, pick, mid, message_ts, gameid, sport, minimal_file, channel_id):
    provider = ANALYSIS_PROVIDERS[provider_key]
    args = get_analysis_args(pick, mid, message_ts, gameid, sport, minimal_file)
    cmd = ["bash", provider["script_name"]] + args
    cwd_path = os.path.join(REPO_DIR, provider["script_dir"])

    print(f"Spawning background job: {cmd} in {cwd_path}")
    env = os.environ.copy()
    env["SLACK_CHANNEL_ID"] = channel_id
    subprocess.Popen(cmd, cwd=cwd_path, env=env)
    print(f"Successfully launched background {provider['label']} analysis.")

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

def process_event(client, req):
    print(f"DEBUG: process_event called! Type: {req.type}")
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

    analysis_providers = selected_analysis_providers(action_id, value_data)
    if analysis_providers:
        displayed_splits = value_data.get("displayed_splits")

        # Refresh splits and create one minimal MD file before launching analysis.
        try:
            refresh_splits_for_game(gameid, sport)
        except Exception as e:
            print(f"Error refreshing splits: {e}")
            
        minimal_file = None
        try:
            minimal_file = create_displayed_splits_md_for_game(pick, gameid, sport, mid, displayed_splits)
            if not minimal_file:
                minimal_file = create_minimal_md_for_game(pick, gameid, sport, mid)
        except Exception as e:
            print(f"Error creating minimal MD splits file: {e}")

        add_slack_reaction(channel_id, message_ts, "hourglass_flowing_sand")

        try:
            for provider_key in analysis_providers:
                launch_analysis_provider(provider_key, pick, mid, message_ts, gameid, sport, minimal_file, channel_id)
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
