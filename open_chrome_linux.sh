#!/bin/bash
PROFILE_DIR="${CHROME_USER_DATA_DIR:-/tmp/chrome-profile}"

# 1. Ensure DISPLAY and XAUTHORITY are set for headless/VNC environment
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

# 2. Clear stale singleton locks if no alive process is using them
for lock in SingletonLock SingletonCookie SingletonSocket; do
  if [ -e "$PROFILE_DIR/$lock" ] || [ -L "$PROFILE_DIR/$lock" ]; then
    TARGET_PID=$(readlink "$PROFILE_DIR/$lock" 2>/dev/null | awk -F'-' '{print $NF}')
    if [ -n "$TARGET_PID" ] && ! kill -0 "$TARGET_PID" 2>/dev/null; then
      rm -f "$PROFILE_DIR/$lock"
    elif [ -z "$TARGET_PID" ]; then
      rm -f "$PROFILE_DIR/$lock"
    fi
  fi
done

# 3. Patch Preferences and Local State to clear crash status and enforce automatic session restore
python3 -c "
import json, os

def patch_prefs(path):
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
        session = data.setdefault('session', {})
        if session.get('restore_on_startup') != 1:
            session['restore_on_startup'] = 1
            modified = True
        if modified:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(data, f)
    except Exception:
        pass

patch_prefs('$PROFILE_DIR/Default/Preferences')
patch_prefs('$PROFILE_DIR/Preferences')
patch_prefs('$PROFILE_DIR/Local State')
" 2>/dev/null || true

# 4. Launch Google Chrome with auto-restore, suppressed crash bubble, and remote debugging
exec google-chrome-stable \
  --remote-debugging-port=9222 \
  --user-data-dir="$PROFILE_DIR" \
  --restore-last-session \
  --hide-crash-restore-bubble \
  --disable-session-crashed-bubble \
  --no-first-run \
  --no-default-browser-check \
  --password-store=basic \
  "$@"