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

# 3. Patch Preferences and Local State to clear crash status, disable profile picker,
#    and select the WallSt profile (matching 'WallSt' / 'wallstsports' in Local State, default 'Default')
WALLST_PROFILE_DIR=$(python3 -c "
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
                wallst_key = 'Default' if ('Default' in info_cache or os.path.isdir(os.path.join(profile_root, 'Default'))) else (next(iter(info_cache.keys()), 'Default'))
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
print(chosen_profile)
" 2>/dev/null || echo "Default")
WALLST_PROFILE_DIR="${WALLST_PROFILE_DIR:-Default}"

# 4. Launch Google Chrome with WallSt profile, auto-restore, suppressed crash bubble, and remote debugging
exec google-chrome-stable \
  --remote-debugging-port=9222 \
  --user-data-dir="$PROFILE_DIR" \
  --profile-directory="$WALLST_PROFILE_DIR" \
  --restore-last-session \
  --hide-crash-restore-bubble \
  --disable-session-crashed-bubble \
  --no-first-run \
  --no-default-browser-check \
  --password-store=basic \
  "$@"