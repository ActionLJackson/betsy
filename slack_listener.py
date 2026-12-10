#!/usr/bin/env python3
import logging
import sys
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass
logging.basicConfig(level=logging.INFO)
logging.getLogger("slack_sdk").setLevel(logging.INFO)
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
from threading import Lock, Thread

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
    "grok": {
        "script_dir": "grok",
        "script_name": "grok-4.5.sh",
        "label": "Grok 4.7",
        "env": {
            "GROK_MODEL": "grok-4.7",
            "GROK_EFFORT": "xhigh",
        },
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
GEMINI_APP_TOKEN = os.getenv("GEMINI_SLACK_APP_TOKEN")
OPENAI_APP_TOKEN = os.getenv("OPENAI_SLACK_APP_TOKEN")
GROK_APP_TOKEN = os.getenv("GROK_SLACK_APP_TOKEN")
BOT_TOKEN = os.getenv("PICKALERTS_SLACK_TOKEN") or os.getenv("SLACK_BOT_TOKEN")
GEMINI_BOT_TOKEN = os.getenv("GEMINI_SLACK_TOKEN") or os.getenv("SLACK_GEMINI_TOKEN") or BOT_TOKEN
OPENAI_BOT_TOKEN = os.getenv("OPENAI_SLACK_TOKEN") or os.getenv("SLACK_OPENAI_TOKEN") or BOT_TOKEN
GROK_BOT_TOKEN = os.getenv("GROK_SLACK_TOKEN") or os.getenv("SLACK_GROK_TOKEN") or BOT_TOKEN
HAS_DEDICATED_GROK_BOT = bool(GROK_BOT_TOKEN and GROK_BOT_TOKEN != BOT_TOKEN)
READ_BOT_TOKEN = os.getenv("SLACK_READ_TOKEN") or os.getenv("BETSY3_SLACK_TOKEN")
if not READ_BOT_TOKEN:
    try:
        import backfill_slack_claude_scores as _bf_scores
        _bf_client = _bf_scores.get_slack_client("CJ6HJ8GAD")
        if _bf_client and getattr(_bf_client, "token", None):
            READ_BOT_TOKEN = _bf_client.token
    except Exception as _bf_err:
        print(f"Warning resolving fallback SLACK_READ_TOKEN: {_bf_err}")

if not APP_TOKEN and not GEMINI_APP_TOKEN:
    print("Error: Neither SLACK_APP_TOKEN nor GEMINI_SLACK_APP_TOKEN is set in environment or env.txt.")
    sys.exit(1)
if not BOT_TOKEN:
    print("Error: PICKALERTS_SLACK_TOKEN / SLACK_BOT_TOKEN is not set.")
    sys.exit(1)

# Initialize Slack Clients
web_client = WebClient(token=BOT_TOKEN)
gemini_web_client = WebClient(token=GEMINI_BOT_TOKEN)
openai_web_client = WebClient(token=OPENAI_BOT_TOKEN)
grok_web_client = WebClient(token=GROK_BOT_TOKEN)
read_web_client = WebClient(token=READ_BOT_TOKEN) if READ_BOT_TOKEN else gemini_web_client
socket_client = SocketModeClient(app_token=APP_TOKEN, web_client=web_client) if APP_TOKEN else None
gemini_socket_client = (
    SocketModeClient(app_token=GEMINI_APP_TOKEN, web_client=gemini_web_client)
    if GEMINI_APP_TOKEN and GEMINI_APP_TOKEN != APP_TOKEN
    else None
)
openai_socket_client = (
    SocketModeClient(app_token=OPENAI_APP_TOKEN, web_client=openai_web_client)
    if OPENAI_APP_TOKEN and OPENAI_APP_TOKEN not in (APP_TOKEN, GEMINI_APP_TOKEN)
    else None
)
GROK_ENABLED = (
    os.environ.get("ENABLE_GROK", "").strip().lower() in ("1", "true", "yes")
    and os.environ.get("DISABLE_GROK", "").strip().lower() not in ("1", "true", "yes")
    and not os.path.isfile(os.path.join(REPO_DIR, ".grok_disabled"))
)
grok_socket_client = (
    SocketModeClient(app_token=GROK_APP_TOKEN, web_client=grok_web_client)
    if GROK_ENABLED and GROK_APP_TOKEN and GROK_APP_TOKEN not in (APP_TOKEN, GEMINI_APP_TOKEN, OPENAI_APP_TOKEN)
    else None
)

PICKALERTS_BOT_USER_ID = "U0B9MTNSVLG"
try:
    _main_auth = web_client.auth_test()
    if _main_auth and _main_auth.get("user_id"):
        PICKALERTS_BOT_USER_ID = _main_auth["user_id"]
        print(f"Resolved Main Slack Bot identity: user={_main_auth.get('user')} user_id={PICKALERTS_BOT_USER_ID}")
except Exception as _main_err:
    print(f"Warning resolving Main bot user_id (defaulting to {PICKALERTS_BOT_USER_ID}): {_main_err}")

GEMINI_BOT_USER_ID = "U0B9KM5JP2L"
try:
    _gem_auth = gemini_web_client.auth_test()
    if _gem_auth and _gem_auth.get("user_id"):
        GEMINI_BOT_USER_ID = _gem_auth["user_id"]
        print(f"Resolved Gemini Slack Bot identity: user={_gem_auth.get('user')} user_id={GEMINI_BOT_USER_ID}")
except Exception as _gem_err:
    print(f"Warning resolving Gemini bot user_id (defaulting to {GEMINI_BOT_USER_ID}): {_gem_err}")

OPENAI_BOT_USER_ID = "U0ASMRQJNMQ"
try:
    _oai_auth = openai_web_client.auth_test()
    if _oai_auth and _oai_auth.get("user_id"):
        OPENAI_BOT_USER_ID = _oai_auth["user_id"]
        print(f"Resolved OpenAI Slack Bot identity: user={_oai_auth.get('user')} user_id={OPENAI_BOT_USER_ID}")
except Exception as _oai_err:
    print(f"Warning resolving OpenAI bot user_id (defaulting to {OPENAI_BOT_USER_ID}): {_oai_err}")

READ_BOT_USER_ID = "U0BKZ0QHJ78"
try:
    _read_auth = read_web_client.auth_test()
    if _read_auth and _read_auth.get("user_id"):
        READ_BOT_USER_ID = _read_auth["user_id"]
        print(f"Resolved Read Slack Bot identity: user={_read_auth.get('user')} user_id={READ_BOT_USER_ID}")
except Exception as _read_err:
    print(f"Warning resolving Read bot user_id (defaulting to {READ_BOT_USER_ID}): {_read_err}")

GROK_BOT_USER_ID = (os.getenv("GROK_BOT_USER_ID") or "").strip()
if HAS_DEDICATED_GROK_BOT:
    try:
        _grok_auth = grok_web_client.auth_test()
        if _grok_auth and _grok_auth.get("user_id"):
            GROK_BOT_USER_ID = _grok_auth["user_id"]
            print(f"Resolved Grok Slack Bot identity: user={_grok_auth.get('user')} user_id={GROK_BOT_USER_ID}")
    except Exception as _grok_err:
        print(f"Warning resolving Grok bot user_id: {_grok_err}")

ALL_OUR_BOT_USER_IDS = {
    uid for uid in (
        PICKALERTS_BOT_USER_ID,
        GEMINI_BOT_USER_ID,
        OPENAI_BOT_USER_ID,
        GROK_BOT_USER_ID,
        READ_BOT_USER_ID,
    ) if uid
}

SLACK_GEMINI_CONFIG_PATH = os.path.join(REPO_DIR, "slack_gemini_chat_config.json")
ACTIVE_CHAT_THREADS_PATH = os.path.join(REPO_DIR, "slack_active_chat_threads.json")
_CHAT_EVENT_LOCK = Lock()
_PROCESSED_CHAT_EVENTS = set()
_MODEL_SHORTCUTS = {
    "argon": "gemini-4-carbon-high",
    "argon-high": "gemini-4-carbon-high",
    "argon-medium": "gemini-4-carbon-high",
    "argon-low": "gemini-4-carbon-high",
    "gemini-4-argon": "gemini-4-carbon-high",
    "gemini-4-argon-high": "gemini-4-carbon-high",
    "gemini-4-argon-medium": "gemini-4-carbon-high",
    "gemini-4-argon-low": "gemini-4-carbon-high",
    "gemini-argon-4": "gemini-4-carbon-high",
    "gemini-argon-4-high": "gemini-4-carbon-high",
    "carbon": "gemini-4-carbon-high",
    "carbon-high": "gemini-4-carbon-high",
    "carbon-medium": "gemini-4-carbon-medium",
    "carbon-low": "gemini-4-carbon-low",
    "neon": "gemini-4-neon-high",
    "neon-high": "gemini-4-neon-high",
    "neon-xhigh": "gemini-4-neon-xhigh",
    "neon-medium": "gemini-4-neon-medium",
    "neon-low": "gemini-4-neon-low",
    "hydrogen": "gemini-4-hydrogen-high",
    "hydrogen-high": "gemini-4-hydrogen-high",
    "hydrogen-xhigh": "gemini-4-hydrogen-xhigh",
    "hydrogen-medium": "gemini-4-hydrogen-medium",
    "hydrogen-low": "gemini-4-hydrogen-low",
    "flash": "gemini-3.8-flash-high",
    "flash-high": "gemini-3.8-flash-high",
    "opus": "claude-opus-5-5-high",
    "sonnet": "claude-sonnet-5-5-high",
    "gpt-oss": "gpt-oss-120b-medium",
    "grok": "grok-4.7",
    "grok-4.7": "grok-4.7",
    "grok47": "grok-4.7",
    "astra": "gpt-6-astra",
    "sol": "gpt-5.6-sol",
    "luna": "gpt-5.6-luna",
}


def normalize_machine_label(raw_machine: str) -> str:
    m = (raw_machine or "").strip().lower()
    if any(k in m for k in ("mac", "studio", "local")):
        return "Mac Studio"
    return "Lightsail"


def load_gemini_chat_config() -> dict:
    default_cfg = {
        "model": resolve_agy_model_name(os.getenv("SLACK_GEMINI_MODEL") or os.getenv("AGY_MODEL") or "gemini-4-carbon-high"),
        "effort": os.getenv("SLACK_GEMINI_EFFORT") or os.getenv("AGY_EFFORT") or "high",
        "machine": normalize_machine_label(os.getenv("SLACK_GEMINI_MACHINE") or "Lightsail"),
        "openai_mode": os.getenv("SLACK_OPENAI_MODE") or "economical",
        "openai_model": os.getenv("SLACK_OPENAI_MODEL") or "gpt-5.6-sol",
        "openai_effort": os.getenv("SLACK_OPENAI_EFFORT") or "low",
        "openai_machine": normalize_machine_label(os.getenv("SLACK_OPENAI_MACHINE") or "Lightsail"),
        "grok_model": os.getenv("SLACK_GROK_MODEL") or "grok-4.7",
        "grok_effort": os.getenv("SLACK_GROK_EFFORT") or "xhigh",
        "grok_machine": normalize_machine_label(os.getenv("SLACK_GROK_MACHINE") or "Lightsail"),
        "daily_codex_limit": int(os.getenv("SLACK_DAILY_CODEX_LIMIT") or 12),
        "codex_calls_today": 0,
        "codex_calls_date": datetime.datetime.now().strftime("%Y-%m-%d"),
    }
    if os.path.isfile(SLACK_GEMINI_CONFIG_PATH):
        try:
            with open(SLACK_GEMINI_CONFIG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                if "account" in saved and "machine" not in saved:
                    saved["machine"] = normalize_machine_label(saved.pop("account"))
                else:
                    saved.pop("account", None)
                if "machine" in saved:
                    saved["machine"] = normalize_machine_label(saved["machine"])
                if "openai_machine" in saved:
                    saved["openai_machine"] = normalize_machine_label(saved["openai_machine"])
                default_cfg.update({k: v for k, v in saved.items() if v is not None})
                if "argon" in str(default_cfg.get("model") or "").lower():
                    default_cfg["model"] = "gemini-4-carbon-high"
        except Exception:
            pass
    today_str = datetime.datetime.now().strftime("%Y-%m-%d")
    if default_cfg.get("codex_calls_date") != today_str:
        default_cfg["codex_calls_date"] = today_str
        default_cfg["codex_calls_today"] = 0
    return default_cfg


def save_gemini_chat_config(cfg: dict) -> None:
    try:
        cfg.pop("account", None)
        with open(SLACK_GEMINI_CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception as e:
        print(f"Error saving slack_gemini_chat_config.json: {e}")


def resolve_agy_model_name(raw_name: str) -> str:
    clean = (raw_name or "").strip().lower()
    if clean in _MODEL_SHORTCUTS:
        return _MODEL_SHORTCUTS[clean]
    if "argon" in clean:
        return "gemini-4-carbon-high"
    return clean or "gemini-4-carbon-high"


def resolve_agy_cli_model(model: str, effort: str) -> str:
    """
    Antigravity CLI (`agy`) model IDs already encode their effort tier suffix
    (e.g. `gemini-4-carbon-high`, `gpt-oss-120b-medium`), and passing a mismatched
    `--effort` flag causes `agy` to exit with a conflict error. Resolve `(model, effort)`
    into a single valid `agy` `--model=<id>` slug.
    """
    m = resolve_agy_model_name(model)
    eff = (effort or "high").strip().lower()
    if m.startswith("gpt-oss-") or m.startswith("gemini-pro-orchestrator"):
        return m
    base = re.sub(r"-(?:low|medium|high|xhigh|max)$", "", m)
    xhigh_capable = {"gemini-4-neon", "gemini-4-hydrogen"}
    tiered_families = {
        "gemini-4-neon",
        "gemini-4-hydrogen",
        "gemini-4-carbon",
        "gemini-3.8-flash",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
    }
    if base in tiered_families:
        if eff in ("xhigh", "max"):
            eff = "xhigh" if base in xhigh_capable else "high"
        elif eff not in ("low", "medium", "high"):
            eff = "high"
        return f"{base}-{eff}"
    return m


def load_active_chat_threads() -> dict:
    if not os.path.isfile(ACTIVE_CHAT_THREADS_PATH):
        return {}
    try:
        with open(ACTIVE_CHAT_THREADS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cutoff = time.time() - 172800  # 48h retention
            return {
                k: v for k, v in data.items()
                if isinstance(v, dict) and float(v.get("updated_at") or 0) >= cutoff
            }
    except Exception:
        pass
    return {}


ACTIVE_CHAT_THREADS = load_active_chat_threads()


def record_active_chat_thread(channel: str, thread_ts: str, provider: str) -> None:
    if not channel or not thread_ts:
        return
    key = f"{channel}:{thread_ts}"
    with _CHAT_EVENT_LOCK:
        ACTIVE_CHAT_THREADS[key] = {
            "provider": provider,
            "channel": channel,
            "thread_ts": thread_ts,
            "updated_at": time.time(),
        }
        if len(ACTIVE_CHAT_THREADS) > 400:
            cutoff = time.time() - 172800
            stale = [k for k, v in ACTIVE_CHAT_THREADS.items() if float(v.get("updated_at") or 0) < cutoff]
            for k in stale:
                ACTIVE_CHAT_THREADS.pop(k, None)
        try:
            with open(ACTIVE_CHAT_THREADS_PATH, "w", encoding="utf-8") as f:
                json.dump(ACTIVE_CHAT_THREADS, f, indent=2)
        except Exception as e:
            print(f"Warning saving active chat threads: {e}")


def remove_active_chat_thread(channel: str, thread_ts: str) -> None:
    key = f"{channel}:{thread_ts}"
    with _CHAT_EVENT_LOCK:
        if key in ACTIVE_CHAT_THREADS:
            ACTIVE_CHAT_THREADS.pop(key, None)
            try:
                with open(ACTIVE_CHAT_THREADS_PATH, "w", encoding="utf-8") as f:
                    json.dump(ACTIVE_CHAT_THREADS, f, indent=2)
            except Exception:
                pass


_READ_REPLIES_COOLDOWN_UNTIL = 0.0


def _extract_retry_after(err, default_sec: float = 32.0) -> float:
    try:
        resp = getattr(err, "response", None)
        headers = getattr(resp, "headers", None) or {}
        ra = headers.get("Retry-After") or headers.get("retry-after")
        if ra is not None:
            return max(5.0, float(ra) + 2.0)
    except Exception:
        pass
    return default_sec


def fetch_slack_thread_messages(channel: str, thread_ts: str, limit: int = 25) -> list:
    global _READ_REPLIES_COOLDOWN_UNTIL
    now = time.time()
    for client in (read_web_client, gemini_web_client, web_client):
        if not client:
            continue
        if client is read_web_client and now < _READ_REPLIES_COOLDOWN_UNTIL:
            continue
        try:
            res = client.conversations_replies(channel=channel, ts=thread_ts, limit=limit)
            msgs = res.get("messages", [])
            if msgs is not None:
                return msgs
        except Exception as exc:
            err_code = getattr(exc, "response", {}).get("error") if hasattr(exc, "response") else ""
            if err_code == "ratelimited" and client is read_web_client:
                wait_s = _extract_retry_after(exc, 32.0)
                _READ_REPLIES_COOLDOWN_UNTIL = time.time() + wait_s
                print(f"[slack-replies] Rate-limited on conversations.replies; cooling down {wait_s:.0f}s.")
            continue
    return []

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
    "grok": {
        "script_dir": "grok",
        "script_name": "grok-4.5.sh",
        "label": "Grok 4.7",
        "timeout_env": "GROK_ANALYSIS_TIMEOUT",
        "timeout": 1800,
        "env": {
            "GROK_MODEL": "grok-4.7",
            "GROK_EFFORT": "xhigh",
        },
    },
}
RUNNING_BATCHES = set()

def db_connect(for_write: bool = False):
    from venv_python import is_standalone_mode
    if for_write and sys.platform != "darwin" and not is_standalone_mode():
        try:
            return psycopg2.connect("dbname='sports' user='postgres' host='127.0.0.1' port='15432' connect_timeout=4")
        except Exception:
            pass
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
    if "grok_analysis" in action_id:
        return ["grok"]
    return []

def launch_analysis_provider(provider_key, pick, mid, message_ts, gameid, sport, minimal_file, channel_id):
    provider = ANALYSIS_PROVIDERS[provider_key]
    args = get_analysis_args(pick, mid, message_ts, gameid, sport, minimal_file)
    cmd = ["bash", provider["script_name"]] + args
    cwd_path = os.path.join(REPO_DIR, provider["script_dir"])

    print(f"Spawning background job: {cmd} in {cwd_path}")
    env = os.environ.copy()
    env["SLACK_CHANNEL_ID"] = channel_id
    for k, v in (provider.get("env") or {}).items():
        env[k] = str(v)
    subprocess.Popen(cmd, cwd=cwd_path, env=env)
    print(f"Successfully launched background {provider['label']} analysis.")

def add_slack_reaction(channel, timestamp, name, preferred_client=None):
    clients = []
    for cl in (preferred_client, web_client, gemini_web_client, openai_web_client, grok_web_client, read_web_client):
        if cl and cl not in clients:
            clients.append(cl)
    last_err = None
    for cl in clients:
        try:
            cl.reactions_add(channel=channel, name=name, timestamp=timestamp)
            print(f"Added reaction :{name}: to message {timestamp}")
            return
        except Exception as e:
            err_code = getattr(e, "response", {}).get("error") if hasattr(e, "response") else ""
            if err_code == "already_reacted":
                return
            last_err = e
            if err_code in ("channel_not_found", "not_in_channel", "missing_scope"):
                continue
            break
    if last_err:
        print(f"Error adding reaction :{name}: {last_err}")

def remove_slack_reaction(channel, timestamp, name, preferred_client=None):
    for cl in (preferred_client, web_client, gemini_web_client, openai_web_client, grok_web_client, read_web_client):
        if not cl:
            continue
        try:
            cl.reactions_remove(channel=channel, name=name, timestamp=timestamp)
            print(f"Removed reaction :{name}: from message {timestamp}")
        except Exception as e:
            err_code = getattr(e, "response", {}).get("error") if hasattr(e, "response") else ""
            if err_code in ("no_reaction", "channel_not_found", "not_in_channel", "missing_scope"):
                continue
            print(f"Error removing reaction :{name}: {e}")


def post_bot_chat_reply(bot_client, bot_user_id: str, bot_label: str, channel: str, thread_ts: str, text: str):
    try:
        return bot_client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=text)
    except Exception as e:
        err_code = getattr(e, "response", {}).get("error") if hasattr(e, "response") else ""
        if err_code in ("not_in_channel", "channel_not_found"):
            try:
                bot_client.conversations_join(channel=channel)
            except Exception:
                pass
            if bot_user_id:
                try:
                    web_client.conversations_invite(channel=channel, users=bot_user_id)
                    print(f"Auto-invited {bot_label} ({bot_user_id}) into channel {channel}")
                except Exception as inv_err:
                    print(f"Auto-invite info for {bot_label} on {channel}: {inv_err}")
            try:
                return bot_client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=text)
            except Exception:
                pass
        # Final fallback via main web_client or read_web_client so reply is never lost
        prefixed = f"*[{bot_label}]*\n{text}"
        for fallback_cl in (web_client, read_web_client, gemini_web_client):
            if fallback_cl and fallback_cl is not bot_client:
                try:
                    return fallback_cl.chat_postMessage(channel=channel, thread_ts=thread_ts, text=prefixed)
                except Exception:
                    continue
        raise e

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
    if "grok_analysis" in action_id:
        return [ANALYSIS_JOBS["grok"]]
    return []

def analysis_batch_key(jobs, message_ts):
    model_keys = ",".join(job["label"].lower() for job in jobs)
    return f"{message_ts}:{model_keys}"

def run_analysis_job(job, args, env):
    cmd = ["bash", job["script_name"]] + args
    cwd_path = os.path.join(REPO_DIR, job["script_dir"])
    timeout_sec = env_timeout(job["timeout_env"], job["timeout"])
    job_env = env.copy()
    for k, v in (job.get("env") or {}).items():
        job_env[k] = str(v)
    print(f"Starting {job['label']} analysis: {cmd} in {cwd_path}")
    try:
        result = subprocess.run(cmd, cwd=cwd_path, env=job_env, timeout=timeout_sec)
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
        job_env = env.copy()
        for k, v in (job.get("env") or {}).items():
            job_env[k] = str(v)
        print(f"Spawning background job: {cmd} in {cwd_path}")
        try:
            subprocess.Popen(cmd, cwd=cwd_path, env=job_env)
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
                messages = fetch_slack_thread_messages(channel=channel, thread_ts=thread_ts, limit=1)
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


def _lookup_thread_pick_context(channel: str, thread_ts: str | None) -> str:
    if not thread_ts:
        return ""
    pick_row = None
    conn = None
    c = None
    try:
        float_ts = float(thread_ts)
        conn = db_connect()
        c = conn.cursor()
        c.execute(
            """
            SELECT mid, vsingameid, expert_name, pick_text, sport, sports_data_id, prop,
                   score_openai, score_gemini, score_claude, average_score, ai_summary
            FROM temp.picks
            WHERE abs(slack_message_id - %s) < 0.001
            LIMIT 1;
            """,
            (float_ts,),
        )
        pick_row = c.fetchone()
        if not pick_row:
            messages = fetch_slack_thread_messages(channel=channel, thread_ts=thread_ts, limit=1)
            if messages:
                p_text = messages[0].get("text", "")
                c.execute(
                    """
                    SELECT mid, vsingameid, expert_name, pick_text, sport, sports_data_id, prop,
                           score_openai, score_gemini, score_claude, average_score, ai_summary
                    FROM temp.picks
                    WHERE pick_text IS NOT NULL AND pick_text != '' AND %s LIKE '%%' || pick_text || '%%'
                    ORDER BY created_at DESC LIMIT 1;
                    """,
                    (p_text,),
                )
                pick_row = c.fetchone()
        if not pick_row:
            return ""

        (
            mid, vsingameid, expert_name, pick_text, sport, sports_data_id, is_prop,
            sc_oa, sc_gem, sc_cl, avg_sc, ai_sum
        ) = pick_row
        ctx_lines = [
            f"Pick ID (mid): {mid} | Expert/Source: {expert_name} | Pick: {pick_text} ({sport})",
            f"Scores -> Avg: {avg_sc}, Gemini: {sc_gem}, OpenAI: {sc_oa}, Claude: {sc_cl}",
        ]
        if ai_sum:
            ctx_lines.append(f"AI Summary:\n{ai_sum}")
        if sports_data_id and sports_data_id > 0:
            c.execute(
                """
                SELECT away_team, home_team, sport, date, status, away_score, home_score,
                       line_spread_dk, line_total_dk, line_moneyline_dk,
                       tickets_dk, cash_dk, tickets_circa, cash_circa, tickets_pk, cash_pk
                FROM sports.data WHERE id = %s
                """,
                (sports_data_id,),
            )
            sd = c.fetchone()
            if sd:
                ctx_lines.append(
                    f"Game #{sports_data_id}: {sd[0]} @ {sd[1]} ({sd[2]}, Date: {sd[3]}, Status: {sd[4]}, Score: {sd[5]}-{sd[6]}) | "
                    f"DK Spread: {sd[7]}, Total: {sd[8]}, ML: {sd[9]}"
                )
        return "\n".join(ctx_lines)
    except Exception:
        return ""
    finally:
        try:
            if c:
                c.close()
            if conn:
                conn.close()
        except Exception:
            pass


def _call_mac_studio_over_tunnel(prompt: str, model: str, effort: str, runner: str = "agy") -> tuple[str, str]:
    """
    Calls the Mac Studio over the reverse SSH tunnel (127.0.0.1:18001 -> Mac Studio 127.0.0.1:8001)
    using HMAC signature verification. Returns (reply_text, machine_label).
    Disabled in standalone Azure VM mode so all prompts execute locally.
    """
    from venv_python import is_standalone_mode
    if is_standalone_mode():
        return "", ""
    import hashlib
    import hmac
    import urllib.request

    secret = b"django-insecure-lurqzi01mosog8mnyuj65@f3wtsv2th0wcvsljjd20x*evpg9r"
    ts_str = str(int(time.time()))
    sig = hmac.new(secret, f"betsy-ops-node:{ts_str}".encode("utf-8"), hashlib.sha256).hexdigest()
    url = "http://127.0.0.1:18001/betsy/api/ops/studio-node/?mode=llm_chat"
    payload = json.dumps({
        "prompt": prompt,
        "model": model,
        "effort": effort,
        "runner": runner,
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "X-Betsy-Ops-Ts": ts_str,
            "X-Betsy-Ops-Sig": sig,
            "Host": "127.0.0.1",
            "User-Agent": "betsy-slack-listener/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=240) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        if data.get("ok") and (data.get("text") or "").strip():
            return data["text"].strip(), data.get("machine") or "Mac Studio"
    return "", ""


def _run_agy_chat_prompt(prompt: str, model: str, effort: str, machine: str) -> tuple[str, str]:
    """
    Executes a conversational prompt via Antigravity CLI (`agy --print`) on the chosen
    machine (`Lightsail` or `Mac Studio`), with automatic failover between machines.
    Never returns any email or username—only the machine label (`Lightsail` or `Mac Studio`).
    """
    target_machine = normalize_machine_label(machine)
    is_on_mac = sys.platform == "darwin"
    from venv_python import is_standalone_mode
    standalone = is_standalone_mode()
    local_linux_label = "Azure VM" if standalone else "Lightsail"
    cli_model = resolve_agy_cli_model(model, effort)

    def _run_on_lightsail() -> tuple[str, str]:
        if not is_on_mac:
            agy_bin = os.environ.get("AGY_BIN") or shutil.which("agy") or "/usr/local/bin/agy"
            cmd = [
                agy_bin,
                "--print",
                prompt,
                f"--model={cli_model}",
                "--print-timeout=240s",
                "--dangerously-skip-permissions",
            ]
            res = subprocess.run(cmd, cwd=REPO_DIR, capture_output=True, text=True, timeout=255)
            out_txt = (res.stdout or "").strip()
            if res.returncode == 0 and out_txt:
                return out_txt, local_linux_label
            if res.returncode == 3 and out_txt:
                cleaned_partial = re.sub(r"\n*AGY_ERROR:.*$", "", out_txt, flags=re.DOTALL).strip()
                if len(cleaned_partial) >= 120:
                    print(f"[gemini-chat] {local_linux_label} agy hit print-timeout rc=3 with {len(cleaned_partial)} chars partial output; using partial.")
                    return cleaned_partial, local_linux_label
            print(f"[gemini-chat] {local_linux_label} agy exited rc={res.returncode}: {(res.stderr or out_txt)[:300]}")
            return "", ""
        else:
            remote_py = (
                "import subprocess, sys; p = sys.stdin.read(); "
                f"r = subprocess.run(['/usr/local/bin/agy', '--print', p, '--model={cli_model}', '--print-timeout=240s', '--dangerously-skip-permissions'], capture_output=True, text=True, timeout=250); "
                "sys.stdout.write(r.stdout or ''); sys.stderr.write(r.stderr or ''); sys.exit(0 if (r.returncode == 0 and (r.stdout or '').strip()) else 1)"
            )
            res = subprocess.run(
                [
                    "ssh", "-S", "none", "-o", "ControlMaster=no", "-o", "ClearAllForwardings=yes",
                    "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "betsy",
                    f"/home/ubuntu/git/betsy/.venv/bin/python -c {remote_py!r}",
                ],
                input=prompt,
                capture_output=True,
                text=True,
                timeout=260,
            )
            if res.returncode == 0 and (res.stdout or "").strip():
                return res.stdout.strip(), "Lightsail"
            print(f"[gemini-chat] Remote Lightsail agy exited rc={res.returncode}: {(res.stderr or res.stdout or '')[:300]}")
            return "", ""

    def _run_on_mac_studio(runner: str = "agy") -> tuple[str, str]:
        if is_on_mac:
            agy_bin = os.environ.get("AGY_BIN") or shutil.which("agy") or "/Users/joe/.gemini/bin/agy"
            cmd = [
                agy_bin,
                "--print",
                prompt,
                f"--model={cli_model}",
                "--print-timeout=240s",
                "--dangerously-skip-permissions",
            ]
            res = subprocess.run(cmd, cwd=REPO_DIR, capture_output=True, text=True, timeout=255)
            if res.returncode == 0 and (res.stdout or "").strip():
                return res.stdout.strip(), "Mac Studio"
            print(f"[gemini-chat] Local Mac Studio agy exited rc={res.returncode}: {(res.stderr or res.stdout or '')[:300]}")
            return "", ""
        else:
            return _call_mac_studio_over_tunnel(prompt=prompt, model=cli_model, effort=effort, runner=runner)

    if standalone and not is_on_mac:
        try:
            out, m_lbl = _run_on_lightsail()
            if out:
                return out, m_lbl
        except Exception as e:
            print(f"[gemini-chat] {local_linux_label} agy error: {e}")
    elif target_machine == "Lightsail":
        try:
            out, m_lbl = _run_on_lightsail()
            if out:
                return out, m_lbl
        except Exception as e:
            print(f"[gemini-chat] Lightsail agy error: {e}")
        try:
            out, m_lbl = _run_on_mac_studio()
            if out:
                return out, f"{m_lbl} (failover)"
        except Exception as e:
            print(f"[gemini-chat] Mac Studio agy failover error: {e}")
    else:
        try:
            out, m_lbl = _run_on_mac_studio()
            if out:
                return out, m_lbl
        except Exception as e:
            print(f"[gemini-chat] Mac Studio agy error: {e}")
        try:
            out, m_lbl = _run_on_lightsail()
            if out:
                return out, f"{m_lbl} (failover)"
        except Exception as e:
            print(f"[gemini-chat] Lightsail agy failover error: {e}")

    # Direct Gemini API fallback if local CLI fails
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY2") or os.getenv("GOOGLE_API_KEY")
    if api_key:
        try:
            from google import genai
            client = genai.Client(api_key=api_key)
            for fb_model in (os.getenv("GEMINI_FALLBACK_MODEL") or "gemini-3.8-flash", "gemini-2.5-pro"):
                try:
                    resp = client.models.generate_content(model=fb_model, contents=prompt)
                    if resp and getattr(resp, "text", None):
                        return resp.text.strip(), f"{local_linux_label} (Direct API {fb_model})"
                except Exception as inner_e:
                    print(f"[gemini-chat] Direct Gemini API ({fb_model}) fallback error: {inner_e}")
        except Exception as e:
            print(f"[gemini-chat] Direct Gemini API client error: {e}")
    return "", ""


def _run_openai_chat_prompt(prompt: str, cfg: dict, force_codex: bool = False, model_override: str = "", effort_override: str = "", machine_override: str = "") -> tuple[str, str, str]:
    """
    Executes an OpenAI Bot (@betsy2) chat request judiciously:
    - In 'economical' mode (default unless force_codex=True or mode=='codex'), routes to a free LLM on
      Mac Studio (local Ollama/LM Studio or free gpt-oss-120b-medium) or Lightsail gpt-oss-120b-medium
      so zero Codex CLI credits are consumed on routine questions.
    - When Codex CLI is explicitly requested ([codex] or mode=='codex') and within daily_codex_limit,
      runs `codex exec` with low reasoning effort by default, falling back to free gpt-oss-120b-medium
      if Codex credits are low or the daily limit is reached.
    Returns (reply_text, model_used, machine_label).
    """
    mode = (cfg.get("openai_mode") or "economical").lower()
    use_codex = force_codex or (mode == "codex")
    daily_limit = int(cfg.get("daily_codex_limit") or 12)
    calls_today = int(cfg.get("codex_calls_today") or 0)
    target_machine = normalize_machine_label(machine_override or cfg.get("openai_machine") or "Lightsail")
    effort = (effort_override or cfg.get("openai_effort") or "low").lower()
    codex_model = model_override or cfg.get("openai_model") or "gpt-5.6-sol"

    from venv_python import is_standalone_mode
    standalone = is_standalone_mode()

    if use_codex and calls_today < daily_limit:
        is_on_mac = sys.platform == "darwin"
        if not standalone and target_machine == "Mac Studio" and not is_on_mac:
            try:
                out, m_lbl = _call_mac_studio_over_tunnel(prompt=prompt, model=codex_model, effort=effort, runner="codex")
                if out:
                    cfg["codex_calls_today"] = calls_today + 1
                    save_gemini_chat_config(cfg)
                    return out, f"codex:{codex_model}", m_lbl
            except Exception as e:
                print(f"[openai-chat] Mac Studio tunnel codex error: {e}")

        codex_bin = shutil.which("codex") or "/usr/bin/codex" or "/usr/local/bin/codex"
        if os.path.exists(codex_bin):
            import tempfile
            candidate_models = []
            for cm in (codex_model, "gpt-6-luna", "gpt-6.1-sol", "gpt-5.6-sol", "gpt-6-astra"):
                if cm and cm not in candidate_models:
                    candidate_models.append(cm)
            for cand_m in candidate_models:
                out_f = tempfile.NamedTemporaryFile(delete=False, suffix=".md")
                out_f.close()
                try:
                    res = subprocess.run(
                        [
                            codex_bin, "exec", "-m", cand_m,
                            "-c", f"model_reasoning_effort={effort}",
                            "-c", 'web_search="disabled"',
                            "--ephemeral", "--dangerously-bypass-approvals-and-sandbox",
                            "-o", out_f.name,
                        ],
                        input=prompt,
                        cwd=REPO_DIR,
                        capture_output=True,
                        text=True,
                        timeout=220,
                    )
                    txt = ""
                    if os.path.exists(out_f.name):
                        with open(out_f.name, "r", encoding="utf-8", errors="replace") as f:
                            txt = f.read().strip()
                    if res.returncode == 0 and txt:
                        cfg["codex_calls_today"] = calls_today + 1
                        save_gemini_chat_config(cfg)
                        mach_lbl = "Mac Studio" if is_on_mac else ("Azure VM" if standalone else "Lightsail")
                        return txt, f"codex:{cand_m}", mach_lbl
                    else:
                        print(f"[openai-chat] Codex CLI ({cand_m}) returned rc={res.returncode} stderr={(res.stderr or '')[:200]}")
                except Exception as e:
                    print(f"[openai-chat] Codex CLI ({cand_m}) error: {e}")
                finally:
                    try:
                        os.unlink(out_f.name)
                    except Exception:
                        pass
            print("[openai-chat] All Codex CLI candidates failed; falling back to free LLM.")

    # Economical / Free LLM path: route directly to GPT-OSS 120B via agy when Ollama/local_llm is paused
    free_model = model_override if (model_override and not use_codex) else "gpt-oss-120b-medium"
    from venv_python import is_ollama_paused
    if sys.platform != "darwin" and not is_ollama_paused():
        try:
            out, m_lbl = _call_mac_studio_over_tunnel(prompt=prompt, model=free_model, effort="medium", runner="local_llm")
            if out:
                return out, free_model, m_lbl
        except Exception as e:
            print(f"[openai-chat] Mac Studio free LLM tunnel info: {e}")

    out, m_lbl = _run_agy_chat_prompt(prompt=prompt, model=free_model, effort="medium", machine=target_machine)
    if out:
        return out, free_model, m_lbl
    return "", free_model, target_machine


def _run_grok_chat_prompt(
    prompt: str,
    model: str = "grok-4.7",
    effort: str = "xhigh",
    machine: str = "Lightsail",
) -> tuple[str, str, str, str]:
    """
    Executes a conversational prompt via Grok CLI (`grok -m grok-4.7 --reasoning-effort xhigh`)
    on the chosen machine (`Lightsail` or `Mac Studio`), with automatic failover between machines.
    Returns `(reply_text, model_used, effort_used, machine_label)`.
    """
    target_machine = normalize_machine_label(machine)
    is_on_mac = sys.platform == "darwin"
    g_model = (model or "grok-4.7").strip()
    if not g_model.lower().startswith("grok"):
        g_model = "grok-4.7"
    g_effort = (effort or "xhigh").strip().lower()
    if g_effort == "max":
        g_effort = "xhigh"
    if g_effort not in ("low", "medium", "high", "xhigh"):
        g_effort = "xhigh"

    def _find_local_grok_bin() -> str | None:
        for cand in (
            os.environ.get("GROK_BIN"),
            shutil.which("grok"),
            os.path.expanduser("~/.grok/bin/grok"),
            os.path.expanduser("~/.local/bin/grok"),
        ):
            if cand and os.path.isfile(cand):
                return cand
        return None

    def _parse_grok_stdout(raw_out: str) -> str:
        raw = (raw_out or "").strip()
        if not raw:
            return ""
        txt = raw
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                if data.get("type") == "error":
                    return ""
                txt = (data.get("text") or "").strip() or raw
        except Exception:
            pass
        while re.match(r"^(?:I'll|I’ll|I will|I have|Next I'll|Next I’ll|Let me)\b", txt, re.IGNORECASE):
            cleaned = re.sub(
                r"^(?:I'll|I’ll|I will|I have|Next I'll|Next I’ll|Let me)[^.!?\n*]+[.!?]\s*",
                "",
                txt,
                flags=re.IGNORECASE,
            )
            if cleaned == txt:
                break
            txt = cleaned.strip()
        return txt

    def _run_local(machine_lbl: str) -> tuple[str, str]:
        grok_bin = _find_local_grok_bin()
        if not grok_bin:
            return "", ""
        cmd = [
            grok_bin,
            "-m", g_model,
            "--reasoning-effort", g_effort,
            "-p", prompt,
            "--max-turns", "8",
            "--permission-mode", "bypassPermissions",
            "--always-approve",
            "--output-format", "json",
            "--no-memory",
        ]
        res = subprocess.run(cmd, cwd=REPO_DIR, capture_output=True, text=True, timeout=300)
        out_txt = _parse_grok_stdout(res.stdout or "")
        if res.returncode == 0 and out_txt:
            return out_txt, machine_lbl
        print(f"[grok-chat] Local {machine_lbl} grok exited rc={res.returncode}: {(res.stderr or res.stdout or '')[:300]}")
        return "", ""

    def _run_on_lightsail() -> tuple[str, str]:
        if not is_on_mac:
            return _run_local("Lightsail")
        remote_py = (
            "import json, os, shutil, subprocess, sys; p = sys.stdin.read(); "
            "gb = shutil.which('grok') or os.path.expanduser('~/.grok/bin/grok'); "
            f"r = subprocess.run([gb, '-m', {g_model!r}, '--reasoning-effort', {g_effort!r}, '-p', p, "
            "'--max-turns', '8', '--permission-mode', 'bypassPermissions', '--always-approve', '--output-format', 'json', '--no-memory'], "
            "cwd='/home/ubuntu/git/betsy', capture_output=True, text=True, timeout=290); "
            "sys.stdout.write(r.stdout or ''); sys.stderr.write(r.stderr or ''); sys.exit(r.returncode)"
        )
        res = subprocess.run(
            [
                "ssh", "-S", "none", "-o", "ControlMaster=no", "-o", "ClearAllForwardings=yes",
                "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "betsy",
                f"/home/ubuntu/git/betsy/.venv/bin/python -c {remote_py!r}",
            ],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=305,
        )
        out_txt = _parse_grok_stdout(res.stdout or "")
        if res.returncode == 0 and out_txt:
            return out_txt, "Lightsail"
        print(f"[grok-chat] Remote Lightsail grok exited rc={res.returncode}: {(res.stderr or res.stdout or '')[:300]}")
        return "", ""

    def _run_on_mac_studio() -> tuple[str, str]:
        if is_on_mac:
            return _run_local("Mac Studio")
        return _call_mac_studio_over_tunnel(prompt=prompt, model=g_model, effort=g_effort, runner="grok")

    order = (
        [(_run_on_lightsail, False), (_run_on_mac_studio, True)]
        if target_machine == "Lightsail"
        else [(_run_on_mac_studio, False), (_run_on_lightsail, True)]
    )
    for fn, is_failover in order:
        try:
            out, m_lbl = fn()
            if out:
                return out, g_model, g_effort, (f"{m_lbl} (failover)" if is_failover else m_lbl)
        except Exception as exc:
            print(f"[grok-chat] Runner error (failover={is_failover}): {exc}")

    return "", g_model, g_effort, target_machine


def _build_clean_thread_history(channel: str, reply_thread_ts: str, current_msg_ts: str) -> list[str]:
    history_lines = []
    try:
        msgs = fetch_slack_thread_messages(channel=channel, thread_ts=reply_thread_ts, limit=25)
        prior = [m for m in msgs if str(m.get("ts") or "") != str(current_msg_ts or "")]
        for m in prior[-12:]:
            raw_m_txt = m.get("text") or ""
            # Strip trailing metadata signature footer from prior bot replies
            m_txt = re.sub(r"\n+_\`[^\`]+\` • [^\n]+_\s*$", "", raw_m_txt).strip()
            m_txt = re.sub(rf"<@{re.escape(GEMINI_BOT_USER_ID)}>", "@Gemini", m_txt, flags=re.IGNORECASE)
            m_txt = re.sub(rf"<@{re.escape(OPENAI_BOT_USER_ID)}>", "@OpenAI", m_txt, flags=re.IGNORECASE)
            m_txt = re.sub(rf"<@{re.escape(READ_BOT_USER_ID)}>", "@OpenAI", m_txt, flags=re.IGNORECASE)
            if GROK_BOT_USER_ID:
                m_txt = re.sub(rf"<@{re.escape(GROK_BOT_USER_ID)}>", "@Grok", m_txt, flags=re.IGNORECASE)
            m_txt = m_txt.strip()
            if not m_txt:
                continue
            u_id = m.get("user") or ""
            if u_id == GEMINI_BOT_USER_ID:
                speaker = "Gemini"
            elif u_id == OPENAI_BOT_USER_ID:
                speaker = "OpenAI"
            elif (GROK_BOT_USER_ID and u_id == GROK_BOT_USER_ID) or raw_m_txt.startswith("*[🚀 Grok 4.7]*") or "_`grok-" in raw_m_txt:
                speaker = "Grok"
            elif bool(m.get("bot_id")) or u_id in ALL_OUR_BOT_USER_IDS:
                speaker = "Alert/Bot"
            else:
                speaker = "User"
            history_lines.append(f"{speaker}: {m_txt[:1500]}")
    except Exception as th_err:
        print(f"[chat-history] Thread history fetch warning: {th_err}")
    return history_lines


def handle_gemini_chat_request(channel: str, reply_thread_ts: str, user_msg_ts: str, raw_text: str, user_id: str | None = None):
    print(f"[gemini-chat] Handling @Gemini chat in channel={channel}, thread={reply_thread_ts}, user_ts={user_msg_ts}")
    add_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand", preferred_client=gemini_web_client)
    try:
        # Strip @bot mention tags (<@U0B9KM5JP2L>) and @gemini / @gemini2
        cleaned = re.sub(rf"<@{re.escape(GEMINI_BOT_USER_ID)}>", "", raw_text or "", flags=re.IGNORECASE).strip()
        cleaned = re.sub(r"^@?gemini2?\b[:,\s-]*", "", cleaned, flags=re.IGNORECASE).strip()

        cfg = load_gemini_chat_config()
        cmd_lower = cleaned.lower()

        if cmd_lower in ("/stop", "stop chat", "/end", "/unfollow"):
            remove_active_chat_thread(channel, reply_thread_ts)
            post_bot_chat_reply(
                gemini_web_client, GEMINI_BOT_USER_ID, "Gemini", channel, reply_thread_ts,
                "🛑 Ended automatic multi-turn follow-ups in this thread. Tag `@Gemini` anytime to resume.",
            )
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=gemini_web_client)
            return

        # Bind this thread as an active multi-turn Gemini conversation
        record_active_chat_thread(channel, reply_thread_ts, "gemini")

        # Inline slash / config commands: /status, /help, /model <m>, /effort <e>, /machine <lightsail|mac>
        if cmd_lower in ("/status", "status", "/help", "help", "/models", "models"):
            resolved_cli_m = resolve_agy_cli_model(cfg["model"], cfg["effort"])
            status_msg = (
                f"*🤖 Gemini Slack Chat Bot Status*\n"
                f"• *Active Model:* `{resolved_cli_m}` (base: `{cfg['model']}`)\n"
                f"• *Reasoning Effort:* `{cfg['effort']}` (`low` | `medium` | `high` | `xhigh` | `max`)\n"
                f"• *Active Machine:* `{cfg['machine']}` (`Lightsail` or `Mac Studio`)\n"
                f"• *Multi-Turn Thread:* Active — just reply in this thread without needing to re-tag `@Gemini`!\n\n"
                f"*Commands you can send me:*\n"
                f"• `@Gemini /model gemini-4-carbon-high` (or shortcuts: `carbon`, `neon`, `neon-xhigh`, `hydrogen`, `flash`, `opus`, `sonnet`, `gpt-oss`)\n"
                f"• `@Gemini /effort high` (`low`, `medium`, `high`, `xhigh`, `max`)\n"
                f"• `@Gemini /machine lightsail` (or `@Gemini /machine mac`)\n"
                f"• `@Gemini [model=neon] [machine=mac] <question>` (one-off override for a single message)\n"
                f"• `@Gemini /grade` (inside a pick thread to run full v2 pick grading & update DB score)\n"
                f"• `/stop` (in thread to stop auto-replying to unmentioned messages)"
            )
            post_bot_chat_reply(gemini_web_client, GEMINI_BOT_USER_ID, "Gemini", channel, reply_thread_ts, status_msg)
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=gemini_web_client)
            return

        m_model_cmd = re.match(r"^/?model\s+([A-Za-z0-9_.-]+)$", cleaned, flags=re.IGNORECASE)
        if m_model_cmd:
            new_model = resolve_agy_model_name(m_model_cmd.group(1))
            cfg["model"] = new_model
            m_eff_suffix = re.search(r"-(low|medium|high|xhigh)$", new_model)
            if m_eff_suffix:
                cfg["effort"] = m_eff_suffix.group(1)
            save_gemini_chat_config(cfg)
            post_bot_chat_reply(
                gemini_web_client, GEMINI_BOT_USER_ID, "Gemini", channel, reply_thread_ts,
                f"✅ Switched Gemini Slack chat model to *`{resolve_agy_cli_model(cfg['model'], cfg['effort'])}`* (effort: `{cfg['effort']}`, machine: `{cfg['machine']}`).",
            )
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=gemini_web_client)
            return

        m_effort_cmd = re.match(r"^/?effort\s+(low|medium|high|xhigh|max)$", cleaned, flags=re.IGNORECASE)
        if m_effort_cmd:
            new_effort = m_effort_cmd.group(1).lower()
            cfg["effort"] = new_effort
            save_gemini_chat_config(cfg)
            post_bot_chat_reply(
                gemini_web_client, GEMINI_BOT_USER_ID, "Gemini", channel, reply_thread_ts,
                f"✅ Switched Gemini reasoning effort to *`{new_effort}`* (resolved model: `{resolve_agy_cli_model(cfg['model'], new_effort)}`, machine: `{cfg['machine']}`).",
            )
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=gemini_web_client)
            return

        m_mach_cmd = re.match(r"^/?(?:machine|account|host)\s+(.+)$", cleaned, flags=re.IGNORECASE)
        if m_mach_cmd:
            cfg["machine"] = normalize_machine_label(m_mach_cmd.group(1))
            save_gemini_chat_config(cfg)
            post_bot_chat_reply(
                gemini_web_client, GEMINI_BOT_USER_ID, "Gemini", channel, reply_thread_ts,
                f"✅ Switched Gemini target machine to *`{cfg['machine']}`* (model: `{resolve_agy_cli_model(cfg['model'], cfg['effort'])}`, effort: `{cfg['effort']}`).",
            )
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=gemini_web_client)
            return

        if cmd_lower in ("/grade", "grade", "grade pick"):
            handle_ai_thread_request(channel, reply_thread_ts, user_msg_ts, ["gemini"], raw_text)
            return

        # Optional inline one-off overrides: [model=...] [effort=...] [machine=...]
        active_model = cfg["model"]
        active_effort = cfg["effort"]
        active_machine = cfg["machine"]

        for tag_key, tag_val in re.findall(r"\[(model|effort|machine|account|host)=([^\]]+)\]", cleaned, flags=re.IGNORECASE):
            tk = tag_key.lower()
            tv = tag_val.strip()
            if tk == "model":
                active_model = resolve_agy_model_name(tv)
                m_sfx = re.search(r"-(low|medium|high|xhigh)$", active_model)
                if m_sfx:
                    active_effort = m_sfx.group(1)
            elif tk == "effort" and tv.lower() in ("low", "medium", "high", "xhigh", "max"):
                active_effort = tv.lower()
            elif tk in ("machine", "account", "host"):
                active_machine = normalize_machine_label(tv)
        cleaned = re.sub(r"\[(model|effort|machine|account|host)=[^\]]+\]", "", cleaned, flags=re.IGNORECASE).strip()

        if not cleaned:
            cleaned = "Hello! How can you help me handicap today's slate?"

        thread_history_lines = _build_clean_thread_history(channel, reply_thread_ts, user_msg_ts)
        pick_ctx = _lookup_thread_pick_context(channel, reply_thread_ts)
        prompt_parts = [
            "You are Gemini, Betsy's sharp sports handicapping & quantitative assistant in a multi-turn Slack conversation with the user.",
            "Respond directly, conversationally, and concisely in Slack-friendly Markdown (`*bold*`, bullet points). Do NOT run shell commands unless needed to check live DB/splits data; if querying PostgreSQL (`dbname=sports user=postgres host=localhost port=5432`), run a single concise Python query via `/home/ubuntu/git/betsy/.venv/bin/python` so you finish well under timeout.",
        ]
        if channel == os.getenv("REF_AI_TOTALS_CHANNEL_ID", "C0CHEL60KBQ"):
            prompt_parts.append(
                "Channel Context: `#ref-ai-totals` — powered by `check_ref_ai_totals.py` (NBA & NFL Referee Crew Over% bias from `sports.game_referees` joined to `sports.data` totals/splits/scores, with live sent alerts logged in `sports.ref_ai_totals_alerts`)."
            )
        if pick_ctx:
            prompt_parts.append(f"Linked Betsy Pick / Game Context for this thread:\n{pick_ctx}")
        if thread_history_lines:
            prompt_parts.append("Prior Conversation in this Slack Thread:\n" + "\n".join(thread_history_lines))
        prompt_parts.append(f"User's New Message:\n{cleaned}")

        full_chat_prompt = "\n\n".join(prompt_parts)
        resolved_model_display = resolve_agy_cli_model(active_model, active_effort)
        reply_text, machine_used = _run_agy_chat_prompt(
            prompt=full_chat_prompt,
            model=active_model,
            effort=active_effort,
            machine=active_machine,
        )

        if not reply_text:
            reply_text = "⚠️ Sorry, I couldn't generate a response right now."
        else:
            footer = f"\n\n_`{resolved_model_display}` • effort `{active_effort}` • `{machine_used}`_"
            reply_text = f"{reply_text}{footer}"

        post_bot_chat_reply(gemini_web_client, GEMINI_BOT_USER_ID, "Gemini", channel, reply_thread_ts, reply_text)
        record_active_chat_thread(channel, reply_thread_ts, "gemini")
        add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=gemini_web_client)
    except Exception as exc:
        print(f"[gemini-chat] Error in handle_gemini_chat_request: {exc}")
        add_slack_reaction(channel, user_msg_ts, "warning", preferred_client=gemini_web_client)
    finally:
        remove_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand", preferred_client=gemini_web_client)


def handle_openai_chat_request(channel: str, reply_thread_ts: str, user_msg_ts: str, raw_text: str):
    print(f"[openai-chat] Handling @OpenAI/@betsy2 chat in channel={channel}, thread={reply_thread_ts}, user_ts={user_msg_ts}")
    add_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand", preferred_client=openai_web_client)
    try:
        cleaned = re.sub(rf"<@{re.escape(OPENAI_BOT_USER_ID)}>", "", raw_text or "", flags=re.IGNORECASE).strip()
        cleaned = re.sub(rf"<@{re.escape(READ_BOT_USER_ID)}>", "", cleaned, flags=re.IGNORECASE).strip()
        cleaned = re.sub(r"^@?(?:be(?:ts|st)y[23]?|open[_-]?ai|chatgpt|codex)\b[:,\s-]*", "", cleaned, flags=re.IGNORECASE).strip()

        cfg = load_gemini_chat_config()
        cmd_lower = cleaned.lower()

        if cmd_lower in ("/stop", "stop chat", "/end", "/unfollow"):
            remove_active_chat_thread(channel, reply_thread_ts)
            post_bot_chat_reply(
                openai_web_client, OPENAI_BOT_USER_ID, "OpenAI", channel, reply_thread_ts,
                "🛑 Ended automatic multi-turn follow-ups in this thread. Tag `@openAI` or `@betsy2` anytime to resume.",
            )
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=openai_web_client)
            return

        # Bind this thread as an active multi-turn OpenAI conversation
        record_active_chat_thread(channel, reply_thread_ts, "openai")

        if cmd_lower in ("/status", "status", "/help", "help"):
            status_msg = (
                f"*🟢 OpenAI / Betsy2 Slack Chat Status (Judicious Codex Mode)*\n"
                f"• *Mode:* `{cfg.get('openai_mode', 'economical')}` (`economical` = free Mac Studio / GPT-OSS 120B by default; `codex` = Codex CLI)\n"
                f"• *Codex CLI Model:* `{cfg.get('openai_model', 'gpt-5.6-sol')}` (effort: `{cfg.get('openai_effort', 'low')}`)\n"
                f"• *Target Machine:* `{cfg.get('openai_machine', 'Lightsail')}`\n"
                f"• *Today's Codex CLI Chat Calls:* `{cfg.get('codex_calls_today', 0)} / {cfg.get('daily_codex_limit', 12)}`\n"
                f"• *Multi-Turn Thread:* Active — just reply in this thread without needing to re-tag `@openAI`!\n\n"
                f"*Commands:*\n"
                f"• `@openAI [codex] <question>` — use real Codex CLI for this message only\n"
                f"• `@openAI /mode economical` (default, saves Codex credits) or `@openAI /mode codex`\n"
                f"• `@openAI /model gpt-6-luna` (or `gpt-6.1-sol`, `gpt-5.6-sol`, `gpt-oss`)\n"
                f"• `@openAI /effort low` (`low`, `medium`, `high`)\n"
                f"• `@openAI /machine lightsail` (or `@openAI /machine mac`)\n"
                f"• `@openAI /limit 15` (set daily Codex chat call cap)\n"
                f"• `@openAI /grade` (inside a pick thread to run full v2 pick grading)\n"
                f"• `/stop` (in thread to stop auto-replying to unmentioned messages)"
            )
            post_bot_chat_reply(openai_web_client, OPENAI_BOT_USER_ID, "OpenAI", channel, reply_thread_ts, status_msg)
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=openai_web_client)
            return

        m_mode = re.match(r"^/?mode\s+(economical|free|codex)$", cleaned, flags=re.IGNORECASE)
        if m_mode:
            val = m_mode.group(1).lower()
            cfg["openai_mode"] = "codex" if val == "codex" else "economical"
            save_gemini_chat_config(cfg)
            post_bot_chat_reply(
                openai_web_client, OPENAI_BOT_USER_ID, "OpenAI", channel, reply_thread_ts,
                f"✅ Switched OpenAI chat mode to *`{cfg['openai_mode']}`* (Codex calls today: `{cfg['codex_calls_today']}/{cfg['daily_codex_limit']}`).",
            )
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=openai_web_client)
            return

        m_lim = re.match(r"^/?limit\s+(\d+)$", cleaned, flags=re.IGNORECASE)
        if m_lim:
            cfg["daily_codex_limit"] = int(m_lim.group(1))
            save_gemini_chat_config(cfg)
            post_bot_chat_reply(
                openai_web_client, OPENAI_BOT_USER_ID, "OpenAI", channel, reply_thread_ts,
                f"✅ Set daily Codex CLI chat limit to *`{cfg['daily_codex_limit']}`* calls/day.",
            )
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=openai_web_client)
            return

        m_mod = re.match(r"^/?model\s+([A-Za-z0-9_.-]+)$", cleaned, flags=re.IGNORECASE)
        if m_mod:
            cfg["openai_model"] = resolve_agy_model_name(m_mod.group(1))
            save_gemini_chat_config(cfg)
            post_bot_chat_reply(
                openai_web_client, OPENAI_BOT_USER_ID, "OpenAI", channel, reply_thread_ts,
                f"✅ Switched OpenAI Codex model to *`{cfg['openai_model']}`*.",
            )
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=openai_web_client)
            return

        m_eff = re.match(r"^/?effort\s+(low|medium|high|xhigh|max)$", cleaned, flags=re.IGNORECASE)
        if m_eff:
            cfg["openai_effort"] = m_eff.group(1).lower()
            save_gemini_chat_config(cfg)
            post_bot_chat_reply(
                openai_web_client, OPENAI_BOT_USER_ID, "OpenAI", channel, reply_thread_ts,
                f"✅ Switched OpenAI reasoning effort to *`{cfg['openai_effort']}`*.",
            )
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=openai_web_client)
            return

        m_mach = re.match(r"^/?(?:machine|account|host)\s+(.+)$", cleaned, flags=re.IGNORECASE)
        if m_mach:
            cfg["openai_machine"] = normalize_machine_label(m_mach.group(1))
            save_gemini_chat_config(cfg)
            post_bot_chat_reply(
                openai_web_client, OPENAI_BOT_USER_ID, "OpenAI", channel, reply_thread_ts,
                f"✅ Switched OpenAI target machine to *`{cfg['openai_machine']}`*.",
            )
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=openai_web_client)
            return

        if cmd_lower in ("/grade", "grade", "grade pick"):
            handle_ai_thread_request(channel, reply_thread_ts, user_msg_ts, ["openai"], raw_text)
            return

        force_codex = bool(re.search(r"\[codex\]", cleaned, flags=re.IGNORECASE))
        cleaned = re.sub(r"\[codex\]", "", cleaned, flags=re.IGNORECASE).strip()

        model_ov = ""
        effort_ov = ""
        mach_ov = ""
        for tag_key, tag_val in re.findall(r"\[(model|effort|machine|account|host)=([^\]]+)\]", cleaned, flags=re.IGNORECASE):
            tk = tag_key.lower()
            tv = tag_val.strip()
            if tk == "model":
                model_ov = resolve_agy_model_name(tv)
            elif tk == "effort":
                effort_ov = tv.lower()
            elif tk in ("machine", "account", "host"):
                mach_ov = normalize_machine_label(tv)
        cleaned = re.sub(r"\[(model|effort|machine|account|host)=[^\]]+\]", "", cleaned, flags=re.IGNORECASE).strip()

        if not cleaned:
            cleaned = "Hello! How can I help you handicap today's slate?"

        thread_history_lines = _build_clean_thread_history(channel, reply_thread_ts, user_msg_ts)
        pick_ctx = _lookup_thread_pick_context(channel, reply_thread_ts)
        prompt_parts = [
            "You are Betsy (OpenAI), a sharp sports handicapping & quantitative assistant in a multi-turn Slack conversation with the user.",
            "Respond directly, conversationally, and concisely in Slack-friendly Markdown (`*bold*`, bullet points). Do NOT run shell commands unless needed to check live DB/splits data.",
        ]
        if pick_ctx:
            prompt_parts.append(f"Linked Betsy Pick / Game Context for this thread:\n{pick_ctx}")
        if thread_history_lines:
            prompt_parts.append("Prior Conversation in this Slack Thread:\n" + "\n".join(thread_history_lines))
        prompt_parts.append(f"User's New Message:\n{cleaned}")

        full_chat_prompt = "\n\n".join(prompt_parts)
        reply_text, model_used, machine_used = _run_openai_chat_prompt(
            prompt=full_chat_prompt,
            cfg=cfg,
            force_codex=force_codex,
            model_override=model_ov,
            effort_override=effort_ov,
            machine_override=mach_ov,
        )

        if not reply_text:
            reply_text = "⚠️ Sorry, I couldn't generate a response right now."
        else:
            footer = f"\n\n_`{model_used}` • `{machine_used}`_"
            reply_text = f"{reply_text}{footer}"

        post_bot_chat_reply(openai_web_client, OPENAI_BOT_USER_ID, "OpenAI", channel, reply_thread_ts, reply_text)
        record_active_chat_thread(channel, reply_thread_ts, "openai")
        add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=openai_web_client)
    except Exception as exc:
        print(f"[openai-chat] Error in handle_openai_chat_request: {exc}")
        add_slack_reaction(channel, user_msg_ts, "warning", preferred_client=openai_web_client)
    finally:
        remove_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand", preferred_client=openai_web_client)


def handle_grok_chat_request(channel: str, reply_thread_ts: str, user_msg_ts: str, raw_text: str):
    print(f"[grok-chat] Handling @Grok (v4.7 xhigh) chat in channel={channel}, thread={reply_thread_ts}, user_ts={user_msg_ts}")
    add_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand", preferred_client=grok_web_client)
    try:
        cleaned = raw_text or ""
        if GROK_BOT_USER_ID:
            cleaned = re.sub(rf"<@{re.escape(GROK_BOT_USER_ID)}>", "", cleaned, flags=re.IGNORECASE).strip()
        cleaned = re.sub(r"^@?grok(?:4\.?7)?\b[:,\s-]*", "", cleaned, flags=re.IGNORECASE).strip()

        cfg = load_gemini_chat_config()
        grok_model = cfg.get("grok_model") or "grok-4.7"
        grok_effort = cfg.get("grok_effort") or "xhigh"
        grok_machine = cfg.get("grok_machine") or "Lightsail"
        cmd_lower = cleaned.lower()

        def _post_grok_msg(body: str):
            final_body = body if HAS_DEDICATED_GROK_BOT else f"*[🚀 Grok 4.7]*\n{body}"
            return post_bot_chat_reply(grok_web_client, GROK_BOT_USER_ID, "Grok", channel, reply_thread_ts, final_body)

        if cmd_lower in ("/stop", "stop chat", "/end", "/unfollow"):
            remove_active_chat_thread(channel, reply_thread_ts)
            _post_grok_msg("🛑 Ended automatic multi-turn follow-ups in this thread. Tag `@Grok` anytime to resume.")
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=grok_web_client)
            return

        record_active_chat_thread(channel, reply_thread_ts, "grok")

        if cmd_lower in ("/status", "status", "/help", "help", "/models", "models"):
            status_msg = (
                f"*🚀 Grok Slack Chat Bot Status*\n"
                f"• *Active Model:* `{grok_model}`\n"
                f"• *Reasoning Effort:* `{grok_effort}` (`low` | `medium` | `high` | `xhigh` — default `xhigh`)\n"
                f"• *Active Machine:* `{grok_machine}` (`Lightsail` or `Mac Studio`)\n"
                f"• *Multi-Turn Thread:* Active — just reply in this thread without needing to re-tag `@Grok`!\n\n"
                f"*Commands you can send me:*\n"
                f"• `@Grok <question>` — ask Grok 4.7 (highest `xhigh` effort, live web search)\n"
                f"• `@Grok /effort xhigh` (`low`, `medium`, `high`, `xhigh`)\n"
                f"• `@Grok /model grok-4.7`\n"
                f"• `@Grok /machine lightsail` (or `@Grok /machine mac`)\n"
                f"• `@Grok [effort=high] [machine=mac] <question>` (one-off override)\n"
                f"• `@Grok /grade` (inside a pick thread to run full Grok 4.7 `xhigh` pick grading & update DB score)\n"
                f"• `/stop` (in thread to stop auto-replying to unmentioned messages)"
            )
            _post_grok_msg(status_msg)
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=grok_web_client)
            return

        m_model_cmd = re.match(r"^/?model\s+([A-Za-z0-9_.-]+)$", cleaned, flags=re.IGNORECASE)
        if m_model_cmd:
            new_model = resolve_agy_model_name(m_model_cmd.group(1))
            cfg["grok_model"] = new_model
            save_gemini_chat_config(cfg)
            _post_grok_msg(f"✅ Switched Grok Slack chat model to *`{new_model}`* (effort: `{grok_effort}`, machine: `{grok_machine}`).")
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=grok_web_client)
            return

        m_effort_cmd = re.match(r"^/?effort\s+(low|medium|high|xhigh|max)$", cleaned, flags=re.IGNORECASE)
        if m_effort_cmd:
            new_effort = "xhigh" if m_effort_cmd.group(1).lower() == "max" else m_effort_cmd.group(1).lower()
            cfg["grok_effort"] = new_effort
            save_gemini_chat_config(cfg)
            _post_grok_msg(f"✅ Switched Grok reasoning effort to *`{new_effort}`* (model: `{grok_model}`, machine: `{grok_machine}`).")
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=grok_web_client)
            return

        m_mach_cmd = re.match(r"^/?(?:machine|account|host)\s+(.+)$", cleaned, flags=re.IGNORECASE)
        if m_mach_cmd:
            cfg["grok_machine"] = normalize_machine_label(m_mach_cmd.group(1))
            save_gemini_chat_config(cfg)
            _post_grok_msg(f"✅ Switched Grok target machine to *`{cfg['grok_machine']}`* (model: `{grok_model}`, effort: `{grok_effort}`).")
            add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=grok_web_client)
            return

        if cmd_lower in ("/grade", "grade", "grade pick"):
            handle_ai_thread_request(channel, reply_thread_ts, user_msg_ts, ["grok"], raw_text)
            return

        active_model = grok_model
        active_effort = grok_effort
        active_machine = grok_machine
        for tag_key, tag_val in re.findall(r"\[(model|effort|machine|account|host)=([^\]]+)\]", cleaned, flags=re.IGNORECASE):
            tk = tag_key.lower()
            tv = tag_val.strip()
            if tk == "model":
                active_model = resolve_agy_model_name(tv)
            elif tk == "effort" and tv.lower() in ("low", "medium", "high", "xhigh", "max"):
                active_effort = "xhigh" if tv.lower() == "max" else tv.lower()
            elif tk in ("machine", "account", "host"):
                active_machine = normalize_machine_label(tv)
        cleaned = re.sub(r"\[(model|effort|machine|account|host)=[^\]]+\]", "", cleaned, flags=re.IGNORECASE).strip()

        if not cleaned:
            cleaned = "Hello! How can you help me handicap today's slate?"

        thread_history_lines = _build_clean_thread_history(channel, reply_thread_ts, user_msg_ts)
        pick_ctx = _lookup_thread_pick_context(channel, reply_thread_ts)
        prompt_parts = [
            "You are Grok 4.7, Betsy's sharp sports handicapping & quantitative assistant in a multi-turn Slack conversation with the user.",
            "Use live web/X search grounding when helpful for injuries, weather, lineups, and breaking news. Respond directly, conversationally, and concisely in Slack-friendly Markdown (`*bold*`, bullet points).",
        ]
        if pick_ctx:
            prompt_parts.append(f"Linked Betsy Pick / Game Context for this thread:\n{pick_ctx}")
        if thread_history_lines:
            prompt_parts.append("Prior Conversation in this Slack Thread:\n" + "\n".join(thread_history_lines))
        prompt_parts.append(f"User's New Message:\n{cleaned}")

        full_chat_prompt = "\n\n".join(prompt_parts)
        reply_text, model_used, effort_used, machine_used = _run_grok_chat_prompt(
            prompt=full_chat_prompt,
            model=active_model,
            effort=active_effort,
            machine=active_machine,
        )

        if not reply_text:
            reply_text = "⚠️ Sorry, Grok couldn't generate a response right now."
        else:
            footer = f"\n\n_`{model_used}` • effort `{effort_used}` • `{machine_used}`_"
            reply_text = f"{reply_text}{footer}"

        _post_grok_msg(reply_text)
        record_active_chat_thread(channel, reply_thread_ts, "grok")
        add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=grok_web_client)
    except Exception as exc:
        print(f"[grok-chat] Error in handle_grok_chat_request: {exc}")
        add_slack_reaction(channel, user_msg_ts, "warning", preferred_client=grok_web_client)
    finally:
        remove_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand", preferred_client=grok_web_client)


def _infer_active_chat_provider_from_thread(channel: str, thread_ts: str | None) -> str | None:
    if not channel or not thread_ts:
        return None
    key = f"{channel}:{thread_ts}"
    with _CHAT_EVENT_LOCK:
        entry = ACTIVE_CHAT_THREADS.get(key)
        if entry and entry.get("provider") in ("gemini", "openai", "grok"):
            return entry["provider"]

    msgs = fetch_slack_thread_messages(channel=channel, thread_ts=thread_ts, limit=15)
    for m in reversed(msgs):
        txt = m.get("text") or ""
        if "_`grok-" in txt or "*🚀 Grok Slack Chat Bot Status*" in txt or "*[🚀 Grok 4.7]*" in txt or "Switched Grok " in txt:
            record_active_chat_thread(channel, thread_ts, "grok")
            return "grok"
        if "• effort `" in txt or "*🤖 Gemini Slack Chat Bot Status*" in txt or "Switched Gemini " in txt:
            record_active_chat_thread(channel, thread_ts, "gemini")
            return "gemini"
        if "_`codex:" in txt or "_`gpt-oss-" in txt or "*🟢 OpenAI / Betsy2 Slack Chat Status*" in txt or "Switched OpenAI " in txt:
            record_active_chat_thread(channel, thread_ts, "openai")
            return "openai"
    return None


def _resolve_watchfrog_channel_id() -> str | None:
    env_cid = (os.getenv("BETSY_WATCHFROG_CHANNEL_ID") or "").strip()
    if env_cid:
        return env_cid
    cache_path = os.path.join(REPO_DIR, ".slack_channel_cache.json")
    if os.path.isfile(cache_path):
        try:
            data = json.loads(open(cache_path, "r", encoding="utf-8").read())
            for k in ("betsy-watchfrog", "betsy_watchfrog", "watchfrog"):
                if data.get(k):
                    return str(data[k]).strip()
        except Exception:
            pass
    return "C0CKXSZFC4A"


def _handle_watchfrog_joe_reply_async(channel: str, thread_ts: str, user_msg_ts: str, sender_user: str, text: str, incident: dict) -> None:
    try:
        add_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand", preferred_client=gemini_web_client)
        import watchdog_ai_agent
        result = watchdog_ai_agent.handle_joe_watchfrog_reply(
            channel_id=channel,
            thread_ts=thread_ts,
            sender_user_id=sender_user,
            reply_text=text,
            incident=incident,
            dry_run=False,
        )
        reply_txt = (result.get("reply") or "").strip()
        if reply_txt:
            post_bot_chat_reply(gemini_web_client, GEMINI_BOT_USER_ID, "Gemini", channel, thread_ts, reply_txt)
        add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=gemini_web_client)
    except Exception as exc:
        print(f"[watchfrog] Error handling Joe reply in {channel}:{thread_ts}: {exc}")
        add_slack_reaction(channel, user_msg_ts, "warning", preferred_client=gemini_web_client)
    finally:
        remove_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand", preferred_client=gemini_web_client)


_WATCHFROG_STATUS_CMD_RE = re.compile(
    r"^(?:(?:<@[A-Z0-9]+>\s+)?)(?:!?(?:watchdog|watchfrog|status|health|check|summary))(?:\s+(status|health|check|summary|triage|force|post|alert))?\s*$",
    re.IGNORECASE,
)


def _is_watchfrog_status_command(text: str) -> tuple[bool, bool]:
    """Returns (is_command, force_triage) for Joe's direct commands in #betsy-watchfrog."""
    m = _WATCHFROG_STATUS_CMD_RE.match((text or "").strip())
    if not m:
        return False, False
    arg = (m.group(1) or "").strip().lower()
    return True, arg in ("triage", "force", "post", "alert")


def _handle_watchfrog_status_command_async(channel: str, reply_thread_ts: str, user_msg_ts: str, force_triage: bool = False) -> None:
    try:
        add_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand", preferred_client=gemini_web_client)
        from venv_python import ensure_venv_env, resolve_venv_python
        venv_py = resolve_venv_python(REPO_DIR)
        venv_env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)
        wd_script = os.path.join(REPO_DIR, "betsy_watchdog.py")
        cmd = [venv_py, "-u", wd_script, "--summary"]
        if force_triage:
            cmd.append("--watchfrog")
        res = subprocess.run(cmd, cwd=REPO_DIR, env=venv_env, capture_output=True, text=True, timeout=240, check=False)
        out_txt = (res.stdout or "").strip()
        if not out_txt:
            err_snip = (res.stderr or f"exit={res.returncode}").strip()[-400:]
            out_txt = f"⚠️ Watchdog returned no summary (`rc={res.returncode}`):\n```{err_snip}```"
        elif len(out_txt) > 3600:
            out_txt = out_txt[:3580] + "\n…_(truncated)_"
        post_bot_chat_reply(gemini_web_client, GEMINI_BOT_USER_ID, "Watchfrog", channel, reply_thread_ts, out_txt)
        add_slack_reaction(channel, user_msg_ts, "white_check_mark", preferred_client=gemini_web_client)
    except Exception as exc:
        print(f"[watchfrog] Error running status command in {channel}: {exc}")
        try:
            post_bot_chat_reply(gemini_web_client, GEMINI_BOT_USER_ID, "Watchfrog", channel, reply_thread_ts, f"⚠️ Watchdog command failed: `{exc}`")
        except Exception:
            pass
        add_slack_reaction(channel, user_msg_ts, "warning", preferred_client=gemini_web_client)
    finally:
        remove_slack_reaction(channel, user_msg_ts, "hourglass_flowing_sand", preferred_client=gemini_web_client)


def dispatch_incoming_message_event(event: dict, source: str = "socket") -> None:
    if not isinstance(event, dict):
        return
    if event.get("subtype") or event.get("bot_id"):
        return
    sender_user = event.get("user") or ""
    if not sender_user or sender_user in ALL_OUR_BOT_USER_IDS or sender_user == "USLACKBOT":
        return

    channel = event.get("channel")
    text = event.get("text", "") or ""
    user_msg_ts = event.get("ts")
    thread_ts = event.get("thread_ts")
    reply_thread_ts = thread_ts or user_msg_ts
    channel_type = event.get("channel_type", "") or ("im" if str(channel or "").startswith("D") else "")

    if not channel or not user_msg_ts:
        return

    # Watchfrog Human-in-the-Loop Incident Resolution & Commands: ONLY accept from Joe admin (UJ6HJ7L2D)
    wf_channel_id = _resolve_watchfrog_channel_id()
    if thread_ts:
        try:
            import watchdog_ai_agent
            wf_incident = watchdog_ai_agent.get_pending_incident_by_thread(thread_ts)
            if wf_incident:
                if not watchdog_ai_agent.is_authorized_joe_user(sender_user):
                    print(
                        f"🔒 [watchfrog] Ignored reply in incident thread {thread_ts} ({channel}) "
                        f"from non-Joe user {sender_user}."
                    )
                    return
                dedup_key = f"watchfrog:{channel}:{user_msg_ts}"
                with _CHAT_EVENT_LOCK:
                    if dedup_key in _PROCESSED_CHAT_EVENTS:
                        return
                    _PROCESSED_CHAT_EVENTS.add(dedup_key)
                print(f"🐸 [watchfrog] ({source}) Processing Joe ({sender_user}) resolution reply in {channel} (thread={thread_ts})")
                Thread(
                    target=_handle_watchfrog_joe_reply_async,
                    args=(channel, thread_ts, user_msg_ts, sender_user, text, wf_incident),
                    daemon=True,
                ).start()
                return
        except Exception as wf_exc:
            print(f"[watchfrog] Incident thread lookup warning: {wf_exc}")

    if wf_channel_id and channel == wf_channel_id and not thread_ts:
        try:
            import watchdog_ai_agent
            if watchdog_ai_agent.is_authorized_joe_user(sender_user):
                is_wf_cmd, force_triage = _is_watchfrog_status_command(text)
                if is_wf_cmd:
                    dedup_key = f"watchfrog-cmd:{channel}:{user_msg_ts}"
                    with _CHAT_EVENT_LOCK:
                        if dedup_key in _PROCESSED_CHAT_EVENTS:
                            return
                        _PROCESSED_CHAT_EVENTS.add(dedup_key)
                    print(f"🐸 [watchfrog] ({source}) Running watchdog status command for Joe ({sender_user}) in {channel} (force_triage={force_triage})")
                    Thread(
                        target=_handle_watchfrog_status_command_async,
                        args=(channel, reply_thread_ts, user_msg_ts, force_triage),
                        daemon=True,
                    ).start()
                    return

                # If Joe answers an open Watchfrog incident directly in-channel (e.g. "1", "2", "restart ..."), route to latest open incident
                clean_txt = text.strip()
                if re.match(r"^[1-4]\b", clean_txt) or any(
                    tok in clean_txt.lower() for tok in ("remember_only", "escalate_only", "restart_service", "kill_duplicate", "pause_vsin", "unpause_vsin")
                ):
                    latest_inc = watchdog_ai_agent.get_latest_open_incident(channel_id=channel)
                    if latest_inc and latest_inc.get("thread_ts"):
                        dedup_key = f"watchfrog:{channel}:{user_msg_ts}"
                        with _CHAT_EVENT_LOCK:
                            if dedup_key in _PROCESSED_CHAT_EVENTS:
                                return
                            _PROCESSED_CHAT_EVENTS.add(dedup_key)
                        target_ts = str(latest_inc["thread_ts"])
                        print(f"🐸 [watchfrog] ({source}) Routing Joe top-level reply in {channel} to open incident thread={target_ts}")
                        Thread(
                            target=_handle_watchfrog_joe_reply_async,
                            args=(channel, target_ts, user_msg_ts, sender_user, text, latest_inc),
                            daemon=True,
                        ).start()
                        return
        except Exception as wf_top_exc:
            print(f"[watchfrog] Top-level Watchfrog handler warning: {wf_top_exc}")

    text_lower = text.lower().strip()
    is_gemini_tag = bool(
        f"<@{GEMINI_BOT_USER_ID.lower()}>" in text_lower
        or re.search(r"(?:^|[\s(\[])@gemini2?\b", text_lower)
        or text_lower.startswith(("gemini ", "gemini:", "gemini,", "gemini2 ", "gemini2:"))
    )
    is_openai_tag = bool(
        f"<@{OPENAI_BOT_USER_ID.lower()}>" in text_lower
        or f"<@{READ_BOT_USER_ID.lower()}>" in text_lower
        or re.search(r"(?:^|[\s(\[])@(?:open[_-]?ai|chatgpt|be(?:ts|st)y[23]?|codex)\b", text_lower)
        or text_lower.startswith(("openai ", "openai:", "openai,", "chatgpt ", "chatgpt:", "betsy2 ", "betsy2:", "besty2 ", "besty2:"))
    )
    is_grok_tag = bool(
        GROK_ENABLED and (
            (GROK_BOT_USER_ID and f"<@{GROK_BOT_USER_ID.lower()}>" in text_lower)
            or re.search(r"(?:^|[\s(\[])@grok(?:4\.?7)?\b", text_lower)
            or text_lower.startswith(("grok ", "grok:", "grok,", "grok47 ", "grok47:", "grok4.7 ", "grok4.7:"))
        )
    )

    # In a 1:1 DM with Gemini (unless explicitly tagging @openAI or @Grok), route to Gemini
    if channel_type == "im" and not is_gemini_tag and not is_openai_tag and not is_grok_tag:
        is_gemini_tag = True

    # Multi-turn continuation: if user replies in an active @Gemini, @openAI, or @Grok thread without re-tagging
    active_thread_provider = None
    if not is_gemini_tag and not is_openai_tag and not is_grok_tag and thread_ts:
        if not ("@claude" in text_lower or "<@u0b9mtnsvlg>" in text_lower):
            active_thread_provider = _infer_active_chat_provider_from_thread(channel, thread_ts)
            if active_thread_provider == "gemini":
                is_gemini_tag = True
            elif active_thread_provider == "openai":
                is_openai_tag = True
            elif active_thread_provider == "grok" and GROK_ENABLED:
                is_grok_tag = True

    if is_gemini_tag or is_openai_tag or is_grok_tag:
        dedup_key = f"{channel}:{user_msg_ts}"
        with _CHAT_EVENT_LOCK:
            if dedup_key in _PROCESSED_CHAT_EVENTS:
                return
            _PROCESSED_CHAT_EVENTS.add(dedup_key)
            if len(_PROCESSED_CHAT_EVENTS) > 1000:
                # Keep most recent half
                for old_k in list(_PROCESSED_CHAT_EVENTS)[:500]:
                    _PROCESSED_CHAT_EVENTS.discard(old_k)

        if is_gemini_tag:
            print(f"[gemini-chat] ({source}) Triggered conversational @Gemini reply in {channel} (thread={reply_thread_ts})")
            Thread(
                target=handle_gemini_chat_request,
                args=(channel, reply_thread_ts, user_msg_ts, text, sender_user),
                daemon=True,
            ).start()
        if is_openai_tag:
            print(f"[openai-chat] ({source}) Triggered conversational @OpenAI reply in {channel} (thread={reply_thread_ts})")
            Thread(
                target=handle_openai_chat_request,
                args=(channel, reply_thread_ts, user_msg_ts, text),
                daemon=True,
            ).start()
        if is_grok_tag:
            print(f"[grok-chat] ({source}) Triggered conversational @Grok (v4.7 xhigh) reply in {channel} (thread={reply_thread_ts})")
            Thread(
                target=handle_grok_chat_request,
                args=(channel, reply_thread_ts, user_msg_ts, text),
                daemon=True,
            ).start()
        return

    if thread_ts:
        requested = []
        if "openai" in text_lower or "chatgpt" in text_lower:
            requested.append("openai")
        if "gemini" in text_lower:
            requested.append("gemini")
        if "claude" in text_lower or "@claude" in text_lower or "<@u0b9mtnsvlg>" in text_lower:
            requested.append("claude")
        if "grok" in text_lower:
            requested.append("grok")

        if requested:
            dedup_key = f"grade:{channel}:{user_msg_ts}"
            with _CHAT_EVENT_LOCK:
                if dedup_key in _PROCESSED_CHAT_EVENTS:
                    return
                _PROCESSED_CHAT_EVENTS.add(dedup_key)
            print(f"Recognized AI thread request ({source}) for {requested} in channel {channel}, thread {thread_ts}")
            Thread(
                target=handle_ai_thread_request,
                args=(channel, thread_ts, user_msg_ts, requested, text),
                daemon=True,
            ).start()


def poll_slack_channels_loop() -> None:
    """
    Rate-limit-safe background poller using `read_web_client` (`betsy3`, which has
    `channels:history` and `groups:history`) + `gemini_web_client` (for `@Gemini` 1:1 DMs).
    Stays strictly under Slack's ~15 req/min custom-app tier limit (~10-11 history calls/min
    total, 0 bursts) and honors HTTP 429 `Retry-After` headers immediately so `betsy3`
    never gets pinned in a `ratelimited` penalty window.
    """
    hot_channels = [
        "CJ6HJ8GAD",    # #betsy
        "C0CHGFTG9AN",  # #goldmine-props
        os.getenv("REF_AI_TOTALS_CHANNEL_ID", "C0CHEL60KBQ"),  # #ref-ai-totals
        "C0AKB9QPHJ8",  # #ai-service-plays
        "C02L4QT5GGZ",  # #betsy-knn
    ]
    _propawinna_cid = (os.getenv("PROPAWINNABAEGO_CHANNEL_ID") or "").strip()
    if _propawinna_cid and _propawinna_cid not in hot_channels:
        hot_channels.append(_propawinna_cid)
    _wf_cid = _resolve_watchfrog_channel_id()
    if _wf_cid and _wf_cid not in hot_channels:
        hot_channels.insert(0, _wf_cid)
    warm_channels = [
        "CJCTM9SBA",    # #general
        "C0BSJDBTV1D",  # #cbb
        "C0BSXP38762",  # #nba
        "C0BSZNJKPR8",  # #nfl
        "C0BTU2YQQ3A",  # #hockey
        "C0C2JCDNTLK",  # #betsy-live
        "C0C5KRJ2SGK",  # #player-props / #vsin-nhl-ai-sorted
        "C0BTU54LMME",  # #sicsports
        "C04CE1FSSHE",  # #worldcup
        "C0CBNUS854N",  # #euro
        "C0BT0SXTM5X",  # #cfb
        "C0BSVKPPHA9",  # #mlb
        "C04C2V39H4Z",  # #ufc
        "C0BTU2155C0",  # #wnba
        "C0790JSAEA2",  # #tennis
    ]

    boot_watermark = time.time() - 90.0
    last_top_ts: dict[str, float] = {}
    last_reply_ts: dict[str, float] = {}
    unavailable_until: dict[str, float] = {}
    cached_gemini_ims: list[str] = []
    last_im_refresh = 0.0
    history_cooldown_until = 0.0
    hot_idx = 0
    warm_idx = 0
    tick_num = 0

    print("[slack-poller] Started rate-limit-safe multi-turn @Gemini / @OpenAI / @Grok channel & thread poller.")
    while True:
        tick_num += 1
        try:
            now = time.time()
            # Refresh @Gemini 1:1 IM channels every 300s (separate gemini2 token)
            if now - last_im_refresh > 300.0:
                last_im_refresh = now
                try:
                    ims = gemini_web_client.conversations_list(types="im", limit=50).get("channels", [])
                    cached_gemini_ims = [
                        im["id"] for im in ims
                        if im.get("id") and im.get("user") not in ("USLACKBOT", None)
                    ]
                except Exception:
                    pass

            with _CHAT_EVENT_LOCK:
                recent_active_entries = sorted(
                    [
                        dict(v) for v in ACTIVE_CHAT_THREADS.values()
                        if now - float(v.get("updated_at") or 0) < 14400
                    ],
                    key=lambda e: float(e.get("updated_at") or 0),
                    reverse=True,
                )

            # Promote channels with chat activity in the last 60m into the hot rotation
            very_recent_cids = [
                e["channel"] for e in recent_active_entries
                if e.get("channel")
                and not str(e["channel"]).startswith("D")
                and now - float(e.get("updated_at") or 0) < 3600
            ]
            eff_hot = []
            for cid in very_recent_cids + hot_channels:
                if cid and cid not in eff_hot and now >= unavailable_until.get(cid, 0.0):
                    eff_hot.append(cid)
            eff_warm = [
                cid for cid in warm_channels
                if now >= unavailable_until.get(cid, 0.0) and cid not in eff_hot
            ]

            # Build tiny 1-2 channel batch per 8s tick (~11 calls/min < 15/min Slack limit)
            batch_cids: list[str] = []
            if now >= history_cooldown_until:
                if eff_hot:
                    batch_cids.append(eff_hot[hot_idx % len(eff_hot)])
                    hot_idx = (hot_idx + 1) % len(eff_hot)
                if eff_warm and (tick_num % 2 == 0):
                    batch_cids.append(eff_warm[warm_idx % len(eff_warm)])
                    warm_idx = (warm_idx + 1) % len(eff_warm)

            checked_threads_this_tick: set[str] = set()

            for cid in batch_cids:
                if time.time() < history_cooldown_until:
                    break
                top_wm = last_top_ts.get(cid, boot_watermark)
                rep_wm = last_reply_ts.get(cid, boot_watermark)
                new_top_wm = top_wm
                new_rep_wm = rep_wm
                hist = None
                last_ch_err = None
                poll_clients = (
                    (read_web_client, gemini_web_client, web_client)
                    if (_wf_cid and cid == _wf_cid)
                    else (read_web_client,)
                )
                seen_cl_ids = set()
                for pcl in poll_clients:
                    if not pcl or id(pcl) in seen_cl_ids:
                        continue
                    seen_cl_ids.add(id(pcl))
                    try:
                        hist = pcl.conversations_history(channel=cid, limit=15).get("messages", [])
                        last_ch_err = None
                        break
                    except Exception as ch_err:
                        last_ch_err = ch_err
                        err_code = getattr(ch_err, "response", {}).get("error") if hasattr(ch_err, "response") else ""
                        if err_code == "ratelimited":
                            wait_s = _extract_retry_after(ch_err, 35.0)
                            history_cooldown_until = time.time() + wait_s
                            print(f"[slack-poller] Rate-limited on conversations.history ({cid}); backing off {wait_s:.0f}s.")
                            break
                        if err_code in ("channel_not_found", "not_in_channel") and len(poll_clients) > 1:
                            continue
                        break
                if hist is None:
                    if last_ch_err is not None:
                        err_code = getattr(last_ch_err, "response", {}).get("error") if hasattr(last_ch_err, "response") else ""
                        if err_code == "ratelimited":
                            break
                        if err_code in ("channel_not_found", "not_in_channel", "is_archived"):
                            ttl = 3600.0 if err_code == "is_archived" else 900.0
                            unavailable_until[cid] = time.time() + ttl
                    continue

                for m in reversed(hist):
                    try:
                        m_ts = float(m.get("ts") or 0)
                    except (TypeError, ValueError):
                        continue
                    if m_ts > new_top_wm:
                        new_top_wm = m_ts
                        if not m.get("bot_id") and not m.get("subtype"):
                            ev = dict(m)
                            ev["channel"] = cid
                            dispatch_incoming_message_event(ev, source="poller-top")

                    lr_raw = m.get("latest_reply")
                    if lr_raw:
                        try:
                            lr_ts = float(lr_raw)
                        except (TypeError, ValueError):
                            lr_ts = 0.0
                        if lr_ts > rep_wm:
                            if lr_ts > new_rep_wm:
                                new_rep_wm = lr_ts
                            parent_ts = m.get("ts")
                            if parent_ts:
                                checked_threads_this_tick.add(f"{cid}:{parent_ts}")
                                reps = fetch_slack_thread_messages(channel=cid, thread_ts=parent_ts, limit=15)
                                for rm in reps[1:]:
                                    try:
                                        rm_ts = float(rm.get("ts") or 0)
                                    except (TypeError, ValueError):
                                        continue
                                    if rm_ts > rep_wm and not rm.get("bot_id") and not rm.get("subtype"):
                                        rev = dict(rm)
                                        rev["channel"] = cid
                                        rev.setdefault("thread_ts", parent_ts)
                                        dispatch_incoming_message_event(rev, source="poller-thread")

                last_top_ts[cid] = new_top_wm
                last_reply_ts[cid] = new_rep_wm

            # Fast-path: directly poll up to 2 recently active multi-turn threads (updated within 45m)
            # Uses conversations.replies (separate Slack rate-limit bucket from conversations.history)
            live_threads = [
                e for e in recent_active_entries
                if now - float(e.get("updated_at") or 0) < 2700
            ][:2]
            for entry in live_threads:
                if time.time() < _READ_REPLIES_COOLDOWN_UNTIL:
                    break
                t_cid = entry.get("channel")
                t_ts = entry.get("thread_ts")
                t_key = f"{t_cid}:{t_ts}"
                if not t_cid or not t_ts or t_key in checked_threads_this_tick:
                    continue
                t_wm = last_reply_ts.get(t_key, max(boot_watermark, float(entry.get("updated_at") or boot_watermark) - 5.0))
                new_t_wm = t_wm
                reps = fetch_slack_thread_messages(channel=t_cid, thread_ts=t_ts, limit=12)
                for rm in reps[1:]:
                    try:
                        rm_ts = float(rm.get("ts") or 0)
                    except (TypeError, ValueError):
                        continue
                    if rm_ts > t_wm and not rm.get("bot_id") and not rm.get("subtype"):
                        if rm_ts > new_t_wm:
                            new_t_wm = rm_ts
                        rev = dict(rm)
                        rev["channel"] = t_cid
                        rev.setdefault("thread_ts", t_ts)
                        dispatch_incoming_message_event(rev, source="poller-active-thread")
                last_reply_ts[t_key] = new_t_wm

            # Poll @Gemini 1:1 DMs every other tick (16s) via gemini2's independent token
            if tick_num % 2 == 0:
                for im_id in cached_gemini_ims:
                    if now < unavailable_until.get(im_id, 0.0):
                        continue
                    im_wm = last_top_ts.get(im_id, boot_watermark)
                    new_im_wm = im_wm
                    try:
                        im_hist = gemini_web_client.conversations_history(channel=im_id, limit=6).get("messages", [])
                    except Exception as im_err:
                        err_code = getattr(im_err, "response", {}).get("error") if hasattr(im_err, "response") else ""
                        if err_code == "ratelimited":
                            break
                        if err_code in ("channel_not_found", "not_in_channel"):
                            unavailable_until[im_id] = time.time() + 900.0
                        continue
                    for m in reversed(im_hist):
                        try:
                            m_ts = float(m.get("ts") or 0)
                        except (TypeError, ValueError):
                            continue
                        if m_ts > new_im_wm:
                            new_im_wm = m_ts
                            if not m.get("bot_id") and not m.get("subtype"):
                                ev = dict(m)
                                ev["channel"] = im_id
                                ev["channel_type"] = "im"
                                dispatch_incoming_message_event(ev, source="poller-im")
                    last_top_ts[im_id] = new_im_wm

        except Exception as loop_err:
            print(f"[slack-poller] Loop warning: {loop_err}")

        time.sleep(8.0)


def process_event(client, req):
    print(f"DEBUG: process_event called! Type: {req.type}")
    # Acknowledge the request immediately
    acknowledgment = SocketModeResponse(envelope_id=req.envelope_id)
    client.send_socket_mode_response(acknowledgment)

    if req.type == "events_api":
        payload = req.payload
        event = payload.get("event", {})
        event_type = event.get("type")
        if event_type in ("message", "app_mention"):
            dispatch_incoming_message_event(event, source="socket")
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

    if not value_str:
        # Pure link/URL buttons in Block Kit send block_actions with empty value
        if action.get("url") and not any(
            k in action_id for k in ("clone_to_sport", "send_to_", "send_chao_health_grades")
        ):
            return
        value_data = {}
    else:
        try:
            value_data = json.loads(value_str)
        except Exception as e:
            print(f"Failed to parse action value JSON for action_id={action_id!r}: {e}")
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
            conn = db_connect(for_write=True)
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

def run_watchdog_monitor_loop() -> None:
    """
    Periodic Watchfrog monitor hooked directly into slack_listener.py.
    Runs `betsy_watchdog.py --cron` every WATCHDOG_INTERVAL_SEC (default 900s = 15m)
    using the repo virtualenv Python so actionable issues & AI triage questions are
    posted to `#betsy-watchfrog` automatically and logged to `betsy_watchdog.log`.
    Coordinated via `/tmp/betsy_watchdog_cron.lock` + cooldowns with OS crontab so
    overlapping ticks never double-post.
    """
    initial_delay = max(5, int(os.getenv("WATCHDOG_INITIAL_DELAY_SEC", "30")))
    interval_sec = max(120, int(os.getenv("WATCHDOG_INTERVAL_SEC", "900")))
    wd_script = os.path.join(REPO_DIR, "betsy_watchdog.py")
    wd_log = os.path.join(REPO_DIR, "betsy_watchdog.log")

    print(f"🐸 [watchfrog-loop] Scheduled betsy_watchdog.py --cron (first check in {initial_delay}s, every {interval_sec}s).")
    time.sleep(initial_delay)

    while True:
        try:
            if os.path.isfile(wd_script):
                from venv_python import ensure_venv_env, resolve_venv_python
                venv_py = resolve_venv_python(REPO_DIR)
                venv_env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)
                extra_bins = [os.path.expanduser("~/.local/bin"), "/home/ubuntu/.local/bin", "/usr/local/bin"]
                path_parts = [p for p in venv_env.get("PATH", "").split(os.pathsep) if p]
                for eb in extra_bins:
                    if eb not in path_parts:
                        path_parts.append(eb)
                venv_env["PATH"] = os.pathsep.join(path_parts)

                with open(wd_log, "a", encoding="utf-8") as lf:
                    lf.write(f"\n[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [slack_listener] Running betsy_watchdog.py --cron\n")
                    lf.flush()
                    res = subprocess.run(
                        [venv_py, "-u", wd_script, "--cron"],
                        cwd=REPO_DIR,
                        env=venv_env,
                        stdin=subprocess.DEVNULL,
                        stdout=lf,
                        stderr=subprocess.STDOUT,
                        timeout=300,
                        check=False,
                    )
                if res.returncode != 0:
                    print(f"[watchfrog-loop] betsy_watchdog.py --cron exited with rc={res.returncode} (see betsy_watchdog.log)")
        except subprocess.TimeoutExpired:
            print("[watchfrog-loop] Warning: betsy_watchdog.py --cron timed out after 300s.")
        except Exception as wd_err:
            print(f"[watchfrog-loop] Loop warning: {wd_err}")

        time.sleep(interval_sec)


if __name__ == "__main__":
    print("Connecting Socket Mode client(s) to Slack...")
    active_socket_clients = []
    for label, sc in (
        ("PickAlerts", socket_client),
        ("Gemini", gemini_socket_client),
        ("OpenAI", openai_socket_client),
        ("Grok", grok_socket_client),
    ):
        if sc is not None:
            try:
                sc.socket_mode_request_listeners.append(process_event)
                sc.connect()
                active_socket_clients.append((label, sc))
                print(f"Socket Mode Client [{label}] is connected.")
            except Exception as sc_err:
                print(f"Warning connecting Socket Mode Client [{label}]: {sc_err}")

    if os.getenv("DISABLE_SLACK_CHAT_POLLER", "0") != "1":
        Thread(target=poll_slack_channels_loop, daemon=True).start()

    if os.getenv("DISABLE_WATCHDOG_LOOP", "0") != "1":
        Thread(target=run_watchdog_monitor_loop, daemon=True).start()

    print("Slack listener is live (Socket Mode + Multi-Turn @Gemini/@OpenAI/@Grok Poller + Watchfrog Monitor).")

    while True:
        try:
            time.sleep(1)
        except KeyboardInterrupt:
            print("Shutting down Socket Mode listener(s).")
            for _, sc in active_socket_clients:
                try:
                    sc.close()
                except Exception:
                    pass
            break
