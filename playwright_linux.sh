#!/usr/bin/env bash
# playwright_linux.sh
# Launches Playwright MCP server on Betsy (Linux) on port 8933.
# Supports multiple browser engines:
#   --browser chrome    (default: /usr/bin/google-chrome-stable with /tmp/chrome-profile WallSt)
#   --browser firefox   (Playwright Firefox with /tmp/firefox-profile)
#   --browser webkit    (Playwright WebKit with /tmp/webkit-profile)
#   --browser chromium  (Playwright Chromium / Chrome-for-Testing with /tmp/chromium-profile)
#   --browser rotate    (Cycles across chrome -> firefox -> chromium -> webkit)

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-$SCRIPT_DIR}"
for _extra_bin in "$HOME"/.nvm/versions/node/*/bin "$HOME/.volta/bin" "$HOME/.local/bin" "/usr/local/bin" "/snap/bin"; do
  if [ -d "$_extra_bin" ]; then
    PATH="${_extra_bin}:${PATH}"
  fi
done
export PATH

PORT="${PLAYWRIGHT_LINUX_PORT:-8933}"
LOG_FILE="/tmp/playwright_mcp_${PORT}.log"
FLAVOR_STATE_FILE="/tmp/playwright_browser_flavor_${PORT}.txt"
PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="python3"
fi

DAEMON_MODE=0
FORCE_RESTART=0
FORCE_REPLICA=0
STOP_MODE=0
BROWSER_FLAVOR="${PLAYWRIGHT_BROWSER:-}"

while [ $# -gt 0 ]; do
  case "$1" in
    --daemon|-d)
      DAEMON_MODE=1
      ;;
    --stop)
      STOP_MODE=1
      ;;
    --restart|-r)
      FORCE_RESTART=1
      ;;
    --force)
      FORCE_REPLICA=1
      ;;
    --browser|-b)
      shift
      BROWSER_FLAVOR="${1:-}"
      ;;
    --browser=*)
      BROWSER_FLAVOR="${1#*=}"
      ;;
    --firefox)
      BROWSER_FLAVOR="firefox"
      ;;
    --webkit)
      BROWSER_FLAVOR="webkit"
      ;;
    --chromium)
      BROWSER_FLAVOR="chromium"
      ;;
    --chrome)
      BROWSER_FLAVOR="chrome"
      ;;
    --rotate-browser|--rotate)
      BROWSER_FLAVOR="rotate"
      ;;
  esac
  shift
done

if [ "$STOP_MODE" -eq 1 ]; then
  echo "🛑 [playwright-linux] Stopping Playwright MCP & browsers on port ${PORT}..."
  pkill -f "@playwright/mcp.*--port ${PORT}" 2>/dev/null || true
  pkill -f "playwright-mcp.*--port ${PORT}" 2>/dev/null || true
  pkill -f "mcp-config-linux-.*-${PORT}" 2>/dev/null || true
  fuser -k "${PORT}/tcp" 2>/dev/null || true
  pkill -f "/tmp/firefox-profile" 2>/dev/null || true
  pkill -f "/tmp/chrome-profile" 2>/dev/null || true
  pkill -f "betsy-chrome-profile" 2>/dev/null || true
  pkill -f "/tmp/chromium-profile" 2>/dev/null || true
  rm -f /tmp/betsy_playwright_mcp_sessions.json 2>/dev/null || true
  exit 0
fi

if [ "$FORCE_REPLICA" -eq 0 ] && [ "${BETSY_REPLICA_MODE:-0}" = "1" ]; then
  if [ "${DISABLE_VSIN_BACKGROUND_CRON:-}" = "1" ] || grep -qs "^DISABLE_VSIN_BACKGROUND_CRON=1" "${REPO_DIR}/.env" "${REPO_DIR}/.env.local"; then
    echo "⏭️ [playwright_linux.sh] Skipping local browser launch on web replica (BETSY_REPLICA_MODE=1 & DISABLE_VSIN_BACKGROUND_CRON=1)."
    exit 0
  fi
fi

is_flavor_installed() {
  case "$1" in
    chrome)
      [ -x /usr/bin/google-chrome-stable ]
      ;;
    firefox)
      compgen -G "${HOME}/.cache/ms-playwright/firefox-*/firefox/firefox" >/dev/null 2>&1
      ;;
    webkit)
      compgen -G "${HOME}/.cache/ms-playwright/webkit-*/pw_run.sh" >/dev/null 2>&1 || compgen -G "${HOME}/.cache/ms-playwright/webkit-*/minibrowser-gtk/*" >/dev/null 2>&1
      ;;
    chromium)
      compgen -G "${HOME}/.cache/ms-playwright/chromium-*/chrome-linux*/chrome" >/dev/null 2>&1
      ;;
    *)
      return 1
      ;;
  esac
}

if [ -z "$BROWSER_FLAVOR" ]; then
  for env_cand in "${REPO_DIR}/.env.local" "${REPO_DIR}/.env"; do
    if [ -f "$env_cand" ]; then
      env_flavor="$(grep -E '^[[:space:]]*PLAYWRIGHT_BROWSER=' "$env_cand" | tail -n 1 | cut -d= -f2- | tr -d '[:space:]"'\''')"
      if [ -n "$env_flavor" ]; then
        BROWSER_FLAVOR="$env_flavor"
        break
      fi
    fi
  done
fi

if [ -z "$BROWSER_FLAVOR" ] && [ -f "$FLAVOR_STATE_FILE" ]; then
  saved_flavor="$(cat "$FLAVOR_STATE_FILE" 2>/dev/null | tr -d '[:space:]')"
  if is_flavor_installed "$saved_flavor"; then
    BROWSER_FLAVOR="$saved_flavor"
  fi
fi

if [ -z "$BROWSER_FLAVOR" ]; then
  if [ -x /usr/bin/google-chrome-stable ]; then
    BROWSER_FLAVOR="chrome"
  elif is_flavor_installed "firefox"; then
    BROWSER_FLAVOR="firefox"
  else
    BROWSER_FLAVOR="chrome"
  fi
fi

if [ "$BROWSER_FLAVOR" = "rotate" ]; then
  LAST_FLAVOR="$(cat "$FLAVOR_STATE_FILE" 2>/dev/null | tr -d '[:space:]')"
  case "$LAST_FLAVOR" in
    chrome)   BROWSER_FLAVOR="firefox" ;;
    firefox)  BROWSER_FLAVOR="chromium" ;;
    chromium) BROWSER_FLAVOR="webkit" ;;
    *)        BROWSER_FLAVOR="chrome" ;;
  esac
  if ! is_flavor_installed "$BROWSER_FLAVOR" && [ -x /usr/bin/google-chrome-stable ]; then
    BROWSER_FLAVOR="chrome"
  fi
  FORCE_RESTART=1
fi

case "$BROWSER_FLAVOR" in
  firefox|webkit|chromium|chrome) ;;
  *) BROWSER_FLAVOR="chrome" ;;
esac

echo "$BROWSER_FLAVOR" > "$FLAVOR_STATE_FILE" 2>/dev/null || true
export NODE_OPTIONS="${NODE_OPTIONS:+$NODE_OPTIONS }--require ${REPO_DIR}/mcp-preload.cjs"

# 1. Ensure DISPLAY and XAUTHORITY are set if VNC / Xvfb display exists
if [ -z "$DISPLAY" ]; then
  if [ -S /tmp/.X11-unix/X1 ]; then
    export DISPLAY=":1"
  elif [ -S /tmp/.X11-unix/X0 ]; then
    export DISPLAY=":0"
  else
    export DISPLAY=":1"
  fi
fi
if [ -z "$XAUTHORITY" ] && [ -f "$HOME/.Xauthority" ]; then
  export XAUTHORITY="$HOME/.Xauthority"
fi

# 2. If --restart passed, stop existing playwright-mcp on $PORT and clear cached session IDs
if [ "$FORCE_RESTART" -eq 1 ]; then
  pkill -f "@playwright/mcp.*--port ${PORT}" 2>/dev/null || true
  pkill -f "playwright-mcp.*--port ${PORT}" 2>/dev/null || true
  pkill -f "mcp-config-linux-.*-${PORT}" 2>/dev/null || true
  fuser -k "${PORT}/tcp" 2>/dev/null || true
  rm -f /tmp/betsy_playwright_mcp_sessions.json 2>/dev/null || true
  sleep 1
fi

prepare_browser_config() {
  local flavor="$1"
  local cfg_out="/tmp/mcp-config-linux-${flavor}-${PORT}.json"
  local profile_dir

  case "$flavor" in
    firefox)
      profile_dir="${FIREFOX_USER_DATA_DIR:-/tmp/firefox-profile}"
      mkdir -p "$profile_dir"
      rm -f "$profile_dir/.parentlock" "$profile_dir/lock" 2>/dev/null || true
      cat > "$cfg_out" <<EOF
{
  "sharedBrowserContext": true,
  "browser": {
    "browserName": "firefox",
    "userDataDir": "${profile_dir}",
    "launchOptions": {
      "headless": false
    },
    "contextOptions": {
      "viewport": {
        "width": 1920,
        "height": 1080
      },
      "locale": "en-US",
      "timezoneId": "America/New_York"
    }
  }
}
EOF
      ;;
    webkit)
      profile_dir="${WEBKIT_USER_DATA_DIR:-/tmp/webkit-profile}"
      mkdir -p "$profile_dir"
      cat > "$cfg_out" <<EOF
{
  "sharedBrowserContext": true,
  "browser": {
    "browserName": "webkit",
    "userDataDir": "${profile_dir}",
    "launchOptions": {
      "headless": false
    },
    "contextOptions": {
      "viewport": {
        "width": 1920,
        "height": 1080
      },
      "locale": "en-US",
      "timezoneId": "America/New_York"
    }
  }
}
EOF
      ;;
    chromium)
      profile_dir="${CHROMIUM_USER_DATA_DIR:-/tmp/chromium-profile}"
      mkdir -p "$profile_dir/Default"
      local target_pid
      target_pid=$(readlink "$profile_dir/SingletonLock" 2>/dev/null | awk -F'-' '{print $NF}')
      if [ -z "$target_pid" ] || ! kill -0 "$target_pid" 2>/dev/null; then
        rm -f "$profile_dir/SingletonLock" "$profile_dir/SingletonCookie" "$profile_dir/SingletonSocket"
      fi
      cat > "$cfg_out" <<EOF
{
  "sharedBrowserContext": true,
  "browser": {
    "browserName": "chromium",
    "userDataDir": "${profile_dir}",
    "launchOptions": {
      "channel": "chrome-for-testing",
      "headless": false,
      "args": [
        "--no-first-run",
        "--no-default-browser-check",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--hide-crash-restore-bubble",
        "--disable-session-crashed-bubble"
      ],
      "ignoreDefaultArgs": [
        "--enable-automation",
        "--use-mock-keychain",
        "--password-store=basic",
        "--disable-sync"
      ]
    },
    "contextOptions": {
      "viewport": {
        "width": 1920,
        "height": 1080
      },
      "locale": "en-US",
      "timezoneId": "America/New_York"
    }
  }
}
EOF
      ;;
    chrome|*)
      if [ -n "${CHROME_USER_DATA_DIR:-}" ]; then
        profile_dir="$CHROME_USER_DATA_DIR"
      elif [ -d "/home/ubuntu/.config/betsy-chrome-profile" ]; then
        profile_dir="/home/ubuntu/.config/betsy-chrome-profile"
      else
        profile_dir="/tmp/chrome-profile"
      fi
      mkdir -p "$profile_dir/Default"
      local target_pid
      target_pid=$(readlink "$profile_dir/SingletonLock" 2>/dev/null | awk -F'-' '{print $NF}')
      if [ -z "$target_pid" ] || ! kill -0 "$target_pid" 2>/dev/null; then
        rm -f "$profile_dir/SingletonLock" "$profile_dir/SingletonCookie" "$profile_dir/SingletonSocket"
      fi
      # Patch Preferences and Local State to select WallSt profile and disable profile picker
      "$PYTHON_BIN" -c "
import json, os

profile_root = '$profile_dir'
chosen_profile = 'Default'

def patch_prefs(path, is_local_state=False):
    global chosen_profile
    if not os.path.exists(path):
        return
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        modified = False
        profile = data.setdefault('profile', {})
        if profile.get('exit_type') != 'Normal':
            profile['exit_type'] = 'Normal'
            modified = True
        if profile.get('exited_cleanly') is not True:
            profile['exited_cleanly'] = True
            modified = True
        if is_local_state:
            info_cache = profile.get('info_cache') or {}
            wallst_key = None
            for k, meta in info_cache.items():
                if not isinstance(meta, dict):
                    continue
                blob = ' '.join(str(meta.get(f) or '') for f in ('name', 'gaia_given_name', 'gaia_name', 'user_name')).lower()
                if 'wallst' in blob:
                    wallst_key = k
                    break
            if not wallst_key:
                wallst_key = 'Default'
            chosen_profile = wallst_key
            if profile.get('picker_shown') is not False:
                profile['picker_shown'] = False
                modified = True
            if profile.get('last_used') != wallst_key:
                profile['last_used'] = wallst_key
                modified = True
            if profile.get('last_active_profiles') != [wallst_key]:
                profile['last_active_profiles'] = [wallst_key]
                modified = True
            profiles_sec = data.setdefault('profiles', {})
            if profiles_sec.get('picker_shown_on_startup') is not False:
                profiles_sec['picker_shown_on_startup'] = False
                modified = True
        session = data.setdefault('session', {})
        if session.get('restore_on_startup') != 1:
            session['restore_on_startup'] = 1
            modified = True
        if modified:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(data, f)
    except Exception:
        pass

patch_prefs('$profile_dir/Local State', is_local_state=True)
patch_prefs('$profile_dir/Default/Preferences')
patch_prefs(os.path.join('$profile_dir', chosen_profile, 'Preferences'))
patch_prefs('$profile_dir/Preferences')
" 2>/dev/null || true

      cat > "$cfg_out" <<EOF
{
  "sharedBrowserContext": true,
  "browser": {
    "browserName": "chromium",
    "userDataDir": "${profile_dir}",
    "launchOptions": {
      "executablePath": "/usr/bin/google-chrome-stable",
      "headless": false,
      "args": [
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--hide-crash-restore-bubble",
        "--disable-session-crashed-bubble"
      ],
      "ignoreDefaultArgs": [
        "--enable-automation",
        "--use-mock-keychain",
        "--password-store=basic",
        "--disable-sync",
        "--disable-component-extensions-with-background-pages",
        "--disable-default-apps"
      ]
    },
    "contextOptions": {
      "viewport": {
        "width": 1920,
        "height": 1080
      },
      "locale": "en-US",
      "timezoneId": "America/New_York"
    }
  }
}
EOF
      ;;
  esac

  echo "$cfg_out"
}

inject_jdawg_cookies() {
  if [ "${SKIP_COOKIE_INJECT:-0}" = "1" ]; then
    return 0
  fi
  "$PYTHON_BIN" -c "
import json, os, pickle, sys
from pathlib import Path
sys.path.insert(0, '$REPO_DIR')
from playwright_mcp_driver import PlaywrightMCPDriver, get_assigned_vsin_account, sanitize_vsin_cookies

repo = Path('$REPO_DIR')
acct = get_assigned_vsin_account()
drv = PlaywrightMCPDriver(mcp_url='http://127.0.0.1:${PORT}/mcp', port=${PORT}, timeout=30.0)
try:
    existing = drv.get_cookies(['https://data.vsin.com', 'https://vsin.com', 'https://www.vsin.com']) or []
    has_live_auth = any(
        isinstance(c, dict) and str(c.get('name') or '') in ('__utp', 'N1owYIiApu__ut')
        for c in existing
    )
    if has_live_auth:
        live_clean = sanitize_vsin_cookies(existing)
        if live_clean:
            (repo / 'vsin_cookies.json').write_text(json.dumps(live_clean, indent=2), encoding='utf-8')
            (repo / f'{acct}_cookies.json').write_text(json.dumps(live_clean, indent=2), encoding='utf-8')
            with open(repo / 'vsin_cookies.pkl', 'wb') as pf:
                pickle.dump(live_clean, pf)
            print(f'✅ [playwright-linux] Preserved & backed up {len(live_clean)} live authenticated VSiN cookie(s) on port ${PORT}.')
    else:
        names = (
            ('julian_cookies.json', 'vsin_cookies.json', 'vsin_cookies.pkl', 'julian_cookies.pkl', 'jdawg.json')
            if acct == 'julian'
            else ('vsin_cookies.json', 'vsin_cookies.pkl', 'pickalerts_cookies.json', 'pickalerts_cookies.pkl')
        )
        cookies = []
        for name in names:
            p = repo / name
            if p.is_file():
                try:
                    if name.endswith('.json'):
                        data = json.loads(p.read_text(encoding='utf-8'))
                    else:
                        with open(p, 'rb') as f:
                            data = pickle.load(f)
                    if isinstance(data, list) and data:
                        cookies.extend(data)
                        break
                except Exception:
                    pass
        clean_cookies = [
            c for c in sanitize_vsin_cookies(cookies)
            if isinstance(c, dict) and str(c.get('name') or '').lower() not in ('cf_clearance', '__cf_bm')
        ]
        if clean_cookies:
            added = drv.add_cookies(clean_cookies)
            print(f'✅ [playwright-linux] Seeded {added} fallback VSiN ({acct}) cookie(s) into port ${PORT} (browser=${BROWSER_FLAVOR}).')
finally:
    drv.quit()
" 2>/dev/null || true
}

if ss -tln 2>/dev/null | grep -q ":${PORT} " || lsof -nP -iTCP:${PORT} -sTCP:LISTEN >/dev/null 2>&1; then
  echo "♻️ [playwright-linux] Playwright MCP already listening on 127.0.0.1:${PORT} (browser=${BROWSER_FLAVOR})."
  inject_jdawg_cookies
  return 0 2>/dev/null || exit 0
fi

start_daemon_with_flavor() {
  local flavor="$1"
  local cfg_file
  cfg_file="$(prepare_browser_config "$flavor")"
  echo "🚀 [playwright-linux] Starting Playwright MCP daemon (${flavor}) on 127.0.0.1:${PORT} (logging to ${LOG_FILE})..."
  rm -f /tmp/betsy_playwright_mcp_sessions.json 2>/dev/null || true
  nohup npx --yes @playwright/mcp@latest \
    --config "$cfg_file" \
    --shared-browser-context \
    --init-script "${REPO_DIR}/stealth.js" \
    --host 127.0.0.1 \
    --port "${PORT}" >> "$LOG_FILE" 2>&1 < /dev/null &
  disown 2>/dev/null || true
  for _ in {1..30}; do
    if ss -tln 2>/dev/null | grep -q ":${PORT} " || lsof -nP -iTCP:${PORT} -sTCP:LISTEN >/dev/null 2>&1; then
      echo "$flavor" > "$FLAVOR_STATE_FILE" 2>/dev/null || true
      echo "✅ [playwright-linux] Playwright MCP (${flavor}) ready on 127.0.0.1:${PORT}."
      inject_jdawg_cookies
      return 0
    fi
    sleep 0.5
  done
  pkill -f "@playwright/mcp.*--port ${PORT}" 2>/dev/null || true
  pkill -f "playwright-mcp.*--port ${PORT}" 2>/dev/null || true
  return 1
}

if [ "$DAEMON_MODE" -eq 1 ]; then
  if start_daemon_with_flavor "$BROWSER_FLAVOR"; then
    return 0 2>/dev/null || exit 0
  fi
  for fallback_flavor in chrome firefox chromium webkit; do
    if [ "$fallback_flavor" = "$BROWSER_FLAVOR" ] || ! is_flavor_installed "$fallback_flavor"; then
      continue
    fi
    echo "⚠️ [playwright-linux] Browser '${BROWSER_FLAVOR}' failed to bind ${PORT}; trying installed fallback '${fallback_flavor}'..."
    if start_daemon_with_flavor "$fallback_flavor"; then
      return 0 2>/dev/null || exit 0
    fi
  done
  echo "⚠️ [playwright-linux] Playwright MCP did not bind port ${PORT} across any installed browser flavor (check ${LOG_FILE})."
  return 1 2>/dev/null || exit 1
else 
  CFG_FILE="$(prepare_browser_config "$BROWSER_FLAVOR")"
  echo "🚀 [playwright-linux] Starting Playwright MCP (${BROWSER_FLAVOR}) on 127.0.0.1:${PORT}..."
  rm -f /tmp/betsy_playwright_mcp_sessions.json 2>/dev/null || true
  (sleep 4 && inject_jdawg_cookies) &
  exec npx --yes @playwright/mcp@latest \
    --config "$CFG_FILE" \
    --shared-browser-context \
    --init-script "${REPO_DIR}/stealth.js" \
    --host 127.0.0.1 \
    --port "${PORT}"
fi
