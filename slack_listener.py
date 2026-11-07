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
import re
import datetime
import shutil
from threading import Thread

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
ANALYSIS_PROVIDERS = {
    "openai": {
        "script_dir": "openai",
        "script_name": "openai-business-v2.sh",
        "label": "OpenAI",
    },
    "gemini": {
        "script_dir": "gemini",
        "script_name": "gemini3-free-v2.sh",
        "label": "Gemini",
    },
    "claude": {
        "script_dir": "claude",
        "script_name": "claude-agy-v2.sh",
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

ANALYSIS_JOBS = {
    "openai": {
        "script_dir": "openai",
        "script_name": "openai-business-v2.sh",
        "label": "OpenAI",
        "timeout_env": "OPENAI_ANALYSIS_TIMEOUT",
        "timeout": 900,
    },
    "gemini": {
        "script_dir": "gemini",
        "script_name": "gemini3-free-v2.sh",
        "label": "Gemini",
        "timeout_env": "GEMINI_ANALYSIS_TIMEOUT",
        "timeout": 1800,
    },
    "claude": {
        "script_dir": "claude",
        "script_name": "claude-agy-v2.sh",
        "label": "Claude",
        "timeout_env": "CLAUDE_ANALYSIS_TIMEOUT",
        "timeout": 1800,
    },
}
RUNNING_BATCHES = set()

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
            subprocess.run([sys.executable, "./pikkit_get_league.py", "--sport", "ufc", "--today"], cwd=REPO_DIR)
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
            subprocess.run([sys.executable, "./monitor_dk_all.py", "print"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./pikkit_get_league.py", "--sport", "mlb", "--today"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./monitor_circa_all.py", "print"], cwd=REPO_DIR)
            subprocess.run([sys.executable, "./monitor_sbd_all.py"], cwd=REPO_DIR)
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
    from fundamental_knn_helper import generate_game_fundamental_knn_context

    gameid_text = str(gameid or "")
    if len(gameid_text) >= 8 and gameid_text[:8].isdigit():
        date_str = f"{gameid_text[:4]}-{gameid_text[4:6]}-{gameid_text[6:8]}"
    else:
        date_str = datetime.datetime.now().strftime("%Y-%m-%d")

    conn = db_connect()
    conn.autocommit = True
    try:
        cursor = conn.cursor()
        return generate_game_fundamental_knn_context(
            cursor,
            gameid_text,
            date_str,
            sport_name,
            pick_text,
            context_id=mid,
            write_missing_context=True,
        )
    finally:
        conn.close()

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

def safe_snapshot_name(value):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_")

def snapshot_context_file(filename, mid, suffix):
    if not filename:
        return filename, []

    splits_dir = os.path.join(REPO_DIR, "todays_splits")
    source_path = os.path.join(splits_dir, filename)
    if not os.path.isfile(source_path):
        print(f"Context snapshot skipped; file not found: {source_path}")
        return filename, []

    timestamp = int(time.time())
    safe_file = safe_snapshot_name(os.path.basename(filename))
    snapshot_name = f"analysis_context_{mid}_{timestamp}_{suffix}_{safe_file}"
    snapshot_path = os.path.join(splits_dir, snapshot_name)
    shutil.copyfile(source_path, snapshot_path)
    print(f"Created context snapshot: {snapshot_path}")
    return snapshot_name, [snapshot_path]

def snapshot_major_context(mid):
    splits_dir = os.path.join(REPO_DIR, "todays_splits")
    sources = ["dk.all.md", "circa.all.md"]
    existing_sources = [
        (name, os.path.join(splits_dir, name))
        for name in sources
        if os.path.isfile(os.path.join(splits_dir, name))
    ]
    if not existing_sources:
        print("Major context snapshot skipped; dk.all.md and circa.all.md were not found.")
        return "MAJOR.md", []

    timestamp = int(time.time())
    snapshot_name = f"analysis_context_{mid}_{timestamp}_major.md"
    snapshot_path = os.path.join(splits_dir, snapshot_name)
    with open(snapshot_path, "w", encoding="utf-8") as out_fh:
        for source_name, source_path in existing_sources:
            with open(source_path, "r", encoding="utf-8", errors="replace") as in_fh:
                out_fh.write(f"\n\n--- {source_name} ---\n")
                out_fh.write(in_fh.read())
                out_fh.write("\n")
    print(f"Created major context snapshot: {snapshot_path}")
    return snapshot_name, [snapshot_path]

def snapshot_analysis_args(args, mid):
    snapshot_args = list(args)
    snapshot_files = []

    if len(snapshot_args) < 4:
        return snapshot_args, snapshot_files

    sport_file = snapshot_args[3]
    if sport_file == "MAJOR.md":
        snapshot_args[3], created_files = snapshot_major_context(mid)
    else:
        snapshot_args[3], created_files = snapshot_context_file(sport_file, mid, "sport")
    snapshot_files.extend(created_files)

    if len(snapshot_args) >= 5 and snapshot_args[4]:
        snapshot_args[4], created_files = snapshot_context_file(snapshot_args[4], mid, "pikkit")
        snapshot_files.extend(created_files)

    return snapshot_args, snapshot_files

def cleanup_snapshot_files(paths):
    for path in paths:
        try:
            os.remove(path)
            print(f"Removed context snapshot: {path}")
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"Error removing context snapshot {path}: {e}")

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

def env_timeout(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default

def analysis_jobs_for_action(action_id):
    if "all_models_analysis" in action_id:
        return [ANALYSIS_JOBS[key] for key in ("openai", "gemini", "claude")]
    if "openai_analysis" in action_id:
        return [ANALYSIS_JOBS["openai"]]
    if "gemini_analysis" in action_id:
        return [ANALYSIS_JOBS["gemini"]]
    if "claude_analysis" in action_id:
        return [ANALYSIS_JOBS["claude"]]
    return []

def analysis_batch_key(jobs, message_ts):
    model_keys = ",".join(job["label"].lower() for job in jobs)
    return f"{message_ts}:{model_keys}"

def run_analysis_job(job, args, env):
    cmd = ["bash", job["script_name"]] + args
    cwd_path = os.path.join(REPO_DIR, job["script_dir"])
    timeout_sec = env_timeout(job["timeout_env"], job["timeout"])
    print(f"Starting {job['label']} analysis: {cmd} in {cwd_path}")
    try:
        result = subprocess.run(cmd, cwd=cwd_path, env=env, timeout=timeout_sec)
        if result.returncode == 0:
            print(f"{job['label']} analysis finished successfully.")
        else:
            print(f"{job['label']} analysis exited with code {result.returncode}.")
        return result.returncode
    except subprocess.TimeoutExpired:
        print(f"{job['label']} analysis timed out after {timeout_sec} seconds.")
        return 124
    except Exception as e:
        print(f"Error running {job['label']} analysis: {e}")
        return 1

def run_analysis_batch(batch_key, jobs, args, env, channel_id, message_ts, snapshot_files):
    try:
        for job in jobs:
            run_analysis_job(job, args, env)
    finally:
        RUNNING_BATCHES.discard(batch_key)
        remove_slack_reaction(channel_id, message_ts, "hourglass_flowing_sand")
        cleanup_snapshot_files(snapshot_files)

def launch_analysis_jobs(jobs, args, channel_id, message_ts, mid, reaction_added=False):
    env = os.environ.copy()
    env["SLACK_CHANNEL_ID"] = channel_id
    batch_key = analysis_batch_key(jobs, message_ts)

    if batch_key in RUNNING_BATCHES:
        print(f"Analysis batch already running for {batch_key}; ignoring duplicate click.")
        if reaction_added:
            remove_slack_reaction(channel_id, message_ts, "hourglass_flowing_sand")
        add_slack_reaction(channel_id, message_ts, "warning")
        return

    if not reaction_added:
        add_slack_reaction(channel_id, message_ts, "hourglass_flowing_sand")

    if len(jobs) == 1:
        job = jobs[0]
        cmd = ["bash", job["script_name"]] + args
        cwd_path = os.path.join(REPO_DIR, job["script_dir"])
        print(f"Spawning background job: {cmd} in {cwd_path}")
        try:
            subprocess.Popen(cmd, cwd=cwd_path, env=env)
            print(f"Successfully launched background {job['label']} analysis.")
        except Exception as e:
            print(f"Error spawning background analysis: {e}")
            remove_slack_reaction(channel_id, message_ts, "hourglass_flowing_sand")
            add_slack_reaction(channel_id, message_ts, "warning")
        return

    RUNNING_BATCHES.add(batch_key)
    args, snapshot_files = snapshot_analysis_args(args, mid)
    labels = ", ".join(job["label"] for job in jobs)
    print(f"Launching sequential all-model batch for {labels}.")
    Thread(
        target=run_analysis_batch,
        args=(batch_key, jobs, args, env, channel_id, message_ts, snapshot_files),
        daemon=True,
    ).start()

def handle_ai_thread_request(channel, thread_ts, user_msg_ts, requested_providers, text):
    print(f"Handling AI thread request in {channel} (thread={thread_ts}, user_ts={user_msg_ts}) for {requested_providers}")
    add_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand")

    try:
        float_ts = float(thread_ts)
    except Exception as e:
        print(f"Invalid thread_ts {thread_ts}: {e}")
        remove_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand")
        add_slack_reaction(channel, user_msg_ts, "warning")
        return

    pick_row = None
    try:
        conn = db_connect()
        c = conn.cursor()
        c.execute("""
            SELECT mid, vsingameid, expert_name, pick_text, sport, sports_data_id, prop
            FROM temp.picks
            WHERE abs(slack_message_id - %s) < 0.001
            LIMIT 1;
        """, (float_ts,))
        pick_row = c.fetchone()

        # Fallback: match by parent message text if slack_message_id not matched
        if not pick_row:
            try:
                res = web_client.conversations_replies(channel=channel, ts=thread_ts, limit=1)
                messages = res.get("messages", [])
                if messages:
                    p_text = messages[0].get("text", "")
                    c.execute("""
                        SELECT mid, vsingameid, expert_name, pick_text, sport, sports_data_id, prop
                        FROM temp.picks
                        WHERE %s LIKE '%%' || pick_text || '%%'
                        ORDER BY created_at DESC LIMIT 1;
                    """, (p_text,))
                    pick_row = c.fetchone()
            except Exception as slack_fetch_err:
                print(f"Error fetching parent message from Slack: {slack_fetch_err}")
    except Exception as db_err:
        print(f"Database error querying pick: {db_err}")
    finally:
        try:
            c.close()
            conn.close()
        except Exception:
            pass

    if not pick_row:
        print(f"Could not find pick record for slack_message_id={thread_ts}")
        remove_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand")
        add_slack_reaction(channel, user_msg_ts, "question")
        return

    mid, vsingameid, expert_name, pick_text, sport, sports_data_id, is_prop = pick_row
    print(f"Found pick mid={mid}, expert={expert_name}, pick='{pick_text}', sports_data_id={sports_data_id}")

    # Build market data context if linked to sports.data
    market_context_lines = []
    if sports_data_id and sports_data_id > 0:
        try:
            conn = db_connect()
            c = conn.cursor()
            c.execute("""
                SELECT home_team, away_team, sport, date,
                       close, close_t, close_ml, total,
                       line_spread_dk, line_total_dk, line_moneyline_dk,
                       tickets_sbd, cash_sbd, tickets_sbd_t, cash_sbd_t, tickets_sbd_ml, cash_sbd_ml
                FROM sports.data WHERE id = %s
            """, (sports_data_id,))
            sd = c.fetchone()
            if sd:
                h_team, a_team, s_sport, g_date, close, close_t, close_ml, total, \
                dk_spread, dk_total, dk_ml, sbd_tkts, sbd_cash, sbd_tkts_t, sbd_cash_t, sbd_tkts_ml, sbd_cash_ml = sd

                market_context_lines.append(f"Associated Matchup: {a_team} @ {h_team} ({s_sport})")
                if g_date:
                    market_context_lines.append(f"Game Start: {g_date}")

                sp_val = dk_spread if dk_spread is not None else close
                if sp_val is not None:
                    line_str = f"Spread Line: {sp_val}"
                    if sbd_cash is not None and sbd_tkts is not None:
                        diff = round(float(sbd_cash) - float(sbd_tkts), 1)
                        line_str += f" | Cash: {sbd_cash}% vs Tkts: {sbd_tkts}% (Divergence: {diff:+}%)"
                    market_context_lines.append(line_str)

                tot_val = dk_total if dk_total is not None else (close_t if close_t is not None else total)
                if tot_val is not None:
                    tot_str = f"Total (Over/Under) Line: {tot_val}"
                    if sbd_cash_t is not None and sbd_tkts_t is not None:
                        diff_t = round(float(sbd_cash_t) - float(sbd_tkts_t), 1)
                        tot_str += f" | Cash: {sbd_cash_t}% vs Tkts: {sbd_tkts_t}% (Divergence: {diff_t:+}%)"
                    market_context_lines.append(tot_str)

                if dk_ml is not None or close_ml is not None:
                    ml_val = dk_ml if dk_ml is not None else close_ml
                    ml_str = f"Moneyline: {ml_val}"
                    if sbd_cash_ml is not None and sbd_tkts_ml is not None:
                        diff_ml = round(float(sbd_cash_ml) - float(sbd_tkts_ml), 1)
                        ml_str += f" | Cash: {sbd_cash_ml}% vs Tkts: {sbd_tkts_ml}% (Divergence: {diff_ml:+}%)"
                    market_context_lines.append(ml_str)
            c.close()
            conn.close()
        except Exception as sd_err:
            print(f"Error fetching game context from sports.data: {sd_err}")

    market_block = "\n".join(f"- {line}" for line in market_context_lines) if market_context_lines else "- No linked sports.data game context."

    custom_prompt = (
        f"Succinctly handicap this player prop / service play: '{expert_name} -- {pick_text}'.\n\n"
        f"Game Market Context & Sharp Signals:\n{market_block}\n\n"
        f"Handicapping Instructions:\n"
        f"- In 1-2 tight paragraphs, evaluate how the game script, team matchup, pace/total, and sharp market divergence impact this play.\n"
        f"- Conclude with your overall prediction stance ('Prediction: strong_agree', 'Prediction: lean_agree', 'Prediction: lean_disagree', or 'Prediction: strong_disagree') and confidence formatted strictly as 'Confidence: X/10'.\n"
        f"- If confidence >= 7.5 emit MAD_GOOD_BET. If confidence <= 2.5 emit VERY_BAD_BET."
    )

    env = os.environ.copy()
    env["CUSTOM_PROMPT"] = custom_prompt
    env["SLACK_CHANNEL_ID"] = channel
    env["AGY_EFFORT"] = "low"

    str_ts = f"{float_ts:.6f}"
    args = [pick_text, str(mid), str_ts]

    jobs = [ANALYSIS_JOBS[k] for k in requested_providers if k in ANALYSIS_JOBS]
    try:
        for job in jobs:
            run_analysis_job(job, args, env)
    finally:
        remove_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand")


def process_event(client, req):
    print(f"DEBUG: process_event called! Type: {req.type}")
    # Acknowledge the request immediately
    acknowledgment = SocketModeResponse(envelope_id=req.envelope_id)
    client.send_socket_mode_response(acknowledgment)

    if req.type == "events_api":
        payload = req.payload
        event = payload.get("event", {})
        event_type = event.get("type")
        if event_type == "message" and not event.get("subtype") and not event.get("bot_id"):
            thread_ts = event.get("thread_ts")
            if thread_ts:
                channel = event.get("channel")
                text = event.get("text", "")
                user_msg_ts = event.get("ts")
                text_lower = text.lower()
                requested = []
                if "openai" in text_lower or "@openai" in text_lower or "chatgpt" in text_lower:
                    requested.append("openai")
                if "gemini" in text_lower or "@gemini" in text_lower:
                    requested.append("gemini")
                if "claude" in text_lower or "@claude" in text_lower:
                    requested.append("claude")

                if requested:
                    print(f"Recognized AI thread request for {requested} in channel {channel}, thread {thread_ts}")
                    Thread(
                        target=handle_ai_thread_request,
                        args=(channel, thread_ts, user_msg_ts, requested, text),
                        daemon=True,
                    ).start()
        return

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

    channel_id = payload.get("container", {}).get("channel_id")
    message_ts = payload.get("container", {}).get("message_ts") or payload.get("message", {}).get("ts")

    # Format timestamp to 6 decimals (Slack standard)
    if message_ts:
        try:
            message_ts = f"{float(message_ts):.6f}"
        except Exception:
            pass

    # Handle clone_to_sport first without requiring pick mid from DB
    if "clone_to_sport" in action_id:
        val_str = action.get("value") or "{}"
        try:
            val_obj = json.loads(val_str)
            target_chan = val_obj.get("target_channel")
            alert_line = val_obj.get("line") or ""
            alert_id = val_obj.get("alert_id")
            if target_chan and not alert_line and val_obj.get("from_message"):
                # Line was too long for the 2000-char button value; use the original
                # message fallback text (Slack HTML-escapes &, <, > in stored text).
                msg_text = (payload.get("message") or {}).get("text") or ""
                alert_line = msg_text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").strip()
            if target_chan and alert_line:
                print(f"Cloning alert to #{target_chan}...")
                post_slack_py = os.path.join(REPO_DIR, "post_slack.py")
                cmd = [sys.executable, post_slack_py, "--alert", alert_line, target_chan]
                subprocess.Popen(cmd, cwd=REPO_DIR)
                if channel_id and message_ts:
                    add_slack_reaction(channel_id, message_ts, "white_check_mark")
            elif target_chan and alert_id:
                print(f"Cloning Django alert id={alert_id} to #{target_chan}...")
                clone_cmd = [
                    sys.executable, "-c",
                    (
                        f"import sys, os; sys.path.insert(0, os.path.join('{REPO_DIR}', 'django')); "
                        f"os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'myproject.settings'); "
                        f"import django; django.setup(); "
                        f"from sports.models import AutomatedPickAlert; "
                        f"from sports.slack_alerts import post_auto_alert; "
                        f"from sports.auto_alerts import provider_results; "
                        f"a = AutomatedPickAlert.objects.get(pk={int(alert_id)}); "
                        f"a.slack_channel = '{target_chan}'; "
                        f"post_auto_alert(a, a.snapshot, provider_results(a.snapshot))"
                    )
                ]
                subprocess.Popen(clone_cmd, cwd=REPO_DIR)
                if channel_id and message_ts:
                    add_slack_reaction(channel_id, message_ts, "white_check_mark")
            else:
                print(f"Missing target_channel or line/alert_id in clone_to_sport payload: {val_obj}")
                if channel_id and message_ts:
                    add_slack_reaction(channel_id, message_ts, "warning")
        except Exception as e:
            print(f"Error cloning alert to sport channel: {e}")
            if channel_id and message_ts:
                add_slack_reaction(channel_id, message_ts, "warning")
        return

    # Handle send_to_betsy, send_to_sicscore, send_to_sicsports, or send_chao_health_grades buttons
    if "send_to_betsy" in action_id or "send_to_sicscore" in action_id or "send_to_sicsports" in action_id or action_id == "send_chao_health_grades":
        val_str = action.get("value") or "{}"
        try:
            val_obj = json.loads(val_str) if isinstance(val_str, str) else val_str
            target_chan = val_obj.get("target_channel", "sicsports")
            msg_text = val_obj.get("message") or val_obj.get("text") or ""

            if msg_text:
                print(f"Posting Dr. Chao health grades message to #{target_chan}...")
                post_slack_py = os.path.join(REPO_DIR, "post_slack.py")
                cmd = [sys.executable, post_slack_py, msg_text, target_chan]
                subprocess.Popen(cmd, cwd=REPO_DIR)
            elif val_obj.get("action") == "send_chao_health_grades":
                sic_script = os.path.join(REPO_DIR, "update_sicscore_gametime.py")
                cmd = [sys.executable, sic_script, "--send-alert", "--channel", target_chan, "--no-button"]
                print(f"Executing {cmd} to send Dr. Chao health grades to #{target_chan}...")
                subprocess.Popen(cmd, cwd=REPO_DIR)

            if channel_id and message_ts:
                add_slack_reaction(channel_id, message_ts, "white_check_mark")
        except Exception as e:
            print(f"Error handling {action_id}: {e}")
            if channel_id and message_ts:
                add_slack_reaction(channel_id, message_ts, "warning")
        return

    mid = value_data.get("mid")
    pick = value_data.get("pick")
    expert = value_data.get("expert")
    gameid = value_data.get("gameid")
    sport = value_data.get("sport", "MAJOR")

    if not mid or not message_ts or not channel_id:
        print(f"Missing crucial payload info (mid={mid}, ts={message_ts}, channel={channel_id})")
        return

    print(f"Received interactive action '{action_id}' for pick mid={mid} at ts {message_ts}")

    analysis_jobs = analysis_jobs_for_action(action_id)
    if analysis_jobs:
        add_slack_reaction(channel_id, message_ts, "hourglass_flowing_sand")
        reaction_added = True

        displayed_splits = value_data.get("displayed_splits")

        # # Refresh splits and create minimal MD file before launching the analysis
        # try:
        #     refresh_splits_for_game(gameid, sport)
        # except Exception as e:
        #     print(f"Error refreshing splits: {e}")

        minimal_file = None
        try:
            minimal_file = create_displayed_splits_md_for_game(pick, gameid, sport, mid, displayed_splits)
            if not minimal_file:
                minimal_file = create_minimal_md_for_game(pick, gameid, sport, mid)
        except Exception as e:
            print(f"Error creating minimal MD splits file: {e}")

        if not minimal_file:
            minimal_file = "NO_DB_CONTEXT.md"

        args = get_analysis_args(pick, mid, message_ts, gameid, sport, minimal_file)
        launch_analysis_jobs(analysis_jobs, args, channel_id, message_ts, mid, reaction_added=reaction_added)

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
