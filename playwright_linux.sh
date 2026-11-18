` #!/usr/bin/env bash
# playwright_linux.sh
# Launches Playwright MCP server on Betsy (Linux) on port 8933 using /usr/bin/google-chrome-stable,
# WallSt profile (/tmp/chrome-profile), mcp-config-linux.json, stealth.js, and jdawg.json cookies.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-$SCRIPT_DIR}"
PROFILE_DIR="${CHROME_USER_DATA_DIR:-/tmp/chrome-profile}"
PORT="${PLAYWRIGHT_LINUX_PORT:-8933}"
LOG_FILE="/tmp/playwright_mcp_${PORT}.log"
PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="python3"
fi

DAEMON_MODE=0
FORCE_RESTART=0
for arg in "$@"; do
  case "$arg" in
    --daemon|-d)
      DAEMON_MODE=1
      ;;
    --restart|-r)
      FORCE_RESTART=1
      ;;
  esac
done

export NODE_OPTIONS="${NODE_OPTIONS:+$NODE_OPTIONS }--require ${REPO_DIR}/mcp-preload.cjs"

# 1. Ensure DISPLAY and XAUTHORITY are set if VNC display exists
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

mkdir -p "$PROFILE_DIR/Default"

# 2. If --restart passed, stop existing playwright-mcp on $PORT
if [ "$FORCE_RESTART" -eq 1 ]; then
  pkill -f "@playwright/mcp.*--port ${PORT}" 2>/dev/null || true
  pkill -f "playwright-mcp.*--port ${PORT}" 2>/dev/null || true
  sleep 1
fi

# 3. Clear stale singleton locks ONLY if no alive process owns SingletonLock
TARGET_PID=$(readlink "$PROFILE_DIR/SingletonLock" 2>/dev/null | awk -F'-' '{print $NF}')
if [ -z "$TARGET_PID" ] || ! kill -0 "$TARGET_PID" 2>/dev/null; then
  rm -f "$PROFILE_DIR/SingletonLock" "$PROFILE_DIR/SingletonCookie" "$PROFILE_DIR/SingletonSocket"
fi

# 4. Patch Preferences and Local State to select WallSt profile and disable profile picker
"$PYTHON_BIN" -c "
import json, os

profile_root = '$PROFILE_DIR'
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

patch_prefs('$PROFILE_DIR/Local State', is_local_state=True)
patch_prefs('$PROFILE_DIR/Default/Preferences')
patch_prefs(os.path.join('$PROFILE_DIR', chosen_profile, 'Preferences'))
patch_prefs('$PROFILE_DIR/Preferences')
" 2>/dev/null || true

inject_jdawg_cookies() {
  "$PYTHON_BIN" -c "
import json, pickle, sys
from pathlib import Path
sys.path.insert(0, '$REPO_DIR')
from playwright_mcp_driver import PlaywrightMCPDriver

repo = Path('$REPO_DIR')
cookies = []
for name in ('jdawg.json', 'jdawg.pkl', 'vsin_cookies.json', 'vsin_cookies.pkl'):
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
        except Exception:
            pass

if cookies:
    drv = PlaywrightMCPDriver(mcp_url='http://127.0.0.1:${PORT}/mcp', port=${PORT}, timeout=30.0)
    added = drv.add_cookies(cookies)
    drv.quit()
    print(f'✅ [playwright-linux] Injected {added} cookie(s) from jdawg.json/vsin_cookies into port ${PORT}.')
" 2>/dev/null || true
}

if ss -tln 2>/dev/null | grep -q ":${PORT} " || lsof -nP -iTCP:${PORT} -sTCP:LISTEN >/dev/null 2>&1; then
  echo "♻️ [playwright-linux] Playwright MCP already listening on 127.0.0.1:${PORT}."
  inject_jdawg_cookies
  return 0 2>/dev/null || exit 0
fi

if [ "$DAEMON_MODE" -eq 1 ]; then
  echo "🚀 [playwright-linux] Starting Playwright MCP daemon on 127.0.0.1:${PORT} (logging to ${LOG_FILE})..."
  nohup npx --yes @playwright/mcp@latest \
    --config "${REPO_DIR}/mcp-config-linux.json" \
    --init-script "${REPO_DIR}/stealth.js" \
    --host 127.0.0.1 \
    --port "${PORT}" >> "$LOG_FILE" 2>&1 < /dev/null &
  for _ in {1..30}; do
    if ss -tln 2>/dev/null | grep -q ":${PORT} " || lsof -nP -iTCP:${PORT} -sTCP:LISTEN >/dev/null 2>&1; then
      echo "✅ [playwright-linux] Playwright MCP ready on 127.0.0.1:${PORT}."
      inject_jdawg_cookies
      return 0 2>/dev/null || exit 0
    fi
    sleep 0.5
  done
  echo "⚠️ [playwright-linux] Playwright MCP did not bind port ${PORT} within 15s (check ${LOG_FILE})."
  return 1 2>/dev/null || exit 1
else
  echo "🚀 [playwright-linux] Starting Playwright MCP on 127.0.0.1:${PORT}..."
  (sleep 4 && inject_jdawg_cookies) &
  exec npx --yes @playwright/mcp@latest \
    --config "${REPO_DIR}/mcp-config-linux.json" \
    --init-script "${REPO_DIR}/stealth.js" \
    --host 127.0.0.1 \
    --port "${PORT}"
fi
