#!/usr/bin/env bash
# setup_standalone_chrome_vnc.sh
#
# Sets up non-headless Google Chrome on persistent virtual X11 display (:1)
# with temporary loopback-only VNC (127.0.0.1:5901) & browser noVNC (127.0.0.1:6080)
# for one-time interactive VSiN + Pikkit login over SSH port-forwarding, then locks
# down VNC, extracts VSiN cookies + PIKKIT_SESSION_ID into .env, and enables persistent
# non-headless Playwright MCP (port 8933) via systemd.
#
# Step 1 (from Mac Terminal — open SSH with local VNC/noVNC port forward):
#   ssh -i ~/.ssh/betsy_azure -L 6080:127.0.0.1:6080 -L 5901:127.0.0.1:5901 ubuntu@20.29.84.45
#
# Step 2 (on the Azure VM — install Chrome/Xvfb/VNC & open interactive Chrome):
#   /home/ubuntu/git/betsy/setup_standalone_chrome_vnc.sh --login-mode
#   -> Open http://127.0.0.1:6080/vnc.html?autoconnect=true&resize=scale on your Mac,
#      sign into VSiN and Pikkit in the open Chrome tabs.
#
# Step 3 (on the Azure VM — stop VNC, save VSiN cookies & PIKKIT_SESSION_ID, start daemon):
#   /home/ubuntu/git/betsy/setup_standalone_chrome_vnc.sh --finish-login

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-/home/ubuntu/git/betsy}"
if [[ ! -d "$REPO_DIR/.git" && -d "$SCRIPT_DIR/.git" ]]; then
  REPO_DIR="$SCRIPT_DIR"
fi
PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
PERSISTENT_PROFILE="/home/ubuntu/.config/betsy-chrome-profile"
TMP_PROFILE="/tmp/chrome-profile"
MCP_PORT=8933

MODE="${1:---login-mode}"

ensure_packages() {
  echo "📦 Checking non-headless Google Chrome, Xvfb, Fluxbox, x11vnc, noVNC, and Node.js..."
  local need_apt=0
  for cmd in Xvfb fluxbox x11vnc websockify; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
      need_apt=1
    fi
  done
  if [[ ! -d /usr/share/novnc ]]; then
    need_apt=1
  fi
  if [[ "$need_apt" -eq 1 ]]; then
    sudo apt-get update -y
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
      xvfb fluxbox x11vnc novnc websockify x11-utils dbus-x11 fonts-liberation wget curl gnupg ca-certificates
  fi

  if [[ ! -x /usr/bin/google-chrome-stable ]]; then
    echo "🌐 Installing official Google Chrome Stable (amd64)..."
    tmp_deb="/tmp/google-chrome-stable_current_amd64.deb"
    wget -q -O "$tmp_deb" https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y "$tmp_deb"
    rm -f "$tmp_deb"
  fi

  if ! command -v npx >/dev/null 2>&1; then
    echo "🟢 Installing Node.js 22 LTS for @playwright/mcp..."
    curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y nodejs
  fi
}

ensure_persistent_profile_symlink() {
  mkdir -p "$PERSISTENT_PROFILE/Default"
  if [[ -d "$TMP_PROFILE" && ! -L "$TMP_PROFILE" ]]; then
    cp -a "$TMP_PROFILE/." "$PERSISTENT_PROFILE/" 2>/dev/null || true
    rm -rf "$TMP_PROFILE"
  fi
  if [[ ! -L "$TMP_PROFILE" ]]; then
    ln -sfn "$PERSISTENT_PROFILE" "$TMP_PROFILE"
  fi
}

ensure_xvfb_service() {
  sudo tee /etc/systemd/system/betsy-xvfb.service >/dev/null << 'EOF'
[Unit]
Description=Betsy Persistent Xvfb Virtual Display :1 (1920x1080x24 for Non-Headless Chrome)
After=network.target

[Service]
Type=simple
User=ubuntu
ExecStartPre=/bin/sh -c 'rm -f /tmp/.X1-lock /tmp/.X11-unix/X1 || true'
ExecStart=/usr/bin/Xvfb :1 -screen 0 1920x1080x24 -ac +extension GLX +render -noreset
ExecStartPost=/bin/sh -c 'sleep 1 && DISPLAY=:1 /usr/bin/fluxbox >/dev/null 2>&1 &'
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable --now betsy-xvfb
  for _ in {1..15}; do
    [[ -S /tmp/.X11-unix/X1 ]] && break
    sleep 0.5
  done
}

stop_vnc_listeners() {
  pkill -f "websockify.*6080" 2>/dev/null || true
  pkill -f "x11vnc.*5901" 2>/dev/null || true
}

set_env_var() {
  local key="$1"
  local val="$2"
  local env_file="${REPO_DIR}/.env"
  touch "$env_file"
  chmod 600 "$env_file"
  if grep -qE "^[[:space:]]*${key}=" "$env_file"; then
    sed -i -E "s|^[[:space:]]*${key}=.*|${key}=${val}|" "$env_file"
  else
    printf '%s=%s\n' "$key" "$val" >> "$env_file"
  fi
}

case "$MODE" in
  --stop-vnc)
    stop_vnc_listeners
    echo "✅ Stopped temporary VNC (127.0.0.1:5901) and noVNC (127.0.0.1:6080) listeners."
    exit 0
    ;;

  --login-mode)
    ensure_packages
    ensure_persistent_profile_symlink
    ensure_xvfb_service

    echo "⏸️ Pausing background Playwright MCP while interactive Chrome uses the profile..."
    sudo systemctl stop betsy-playwright 2>/dev/null || true
    bash "${REPO_DIR}/playwright_linux.sh" --stop 2>/dev/null || true
    pkill -f "google-chrome.*chrome-profile" 2>/dev/null || true
    sleep 1
    rm -f "$PERSISTENT_PROFILE/SingletonLock" "$PERSISTENT_PROFILE/SingletonCookie" "$PERSISTENT_PROFILE/SingletonSocket" 2>/dev/null || true

    stop_vnc_listeners
    echo "🖥️ Starting loopback-only x11vnc (127.0.0.1:5901) and browser noVNC (127.0.0.1:6080)..."
    nohup x11vnc -display :1 -localhost -rfbport 5901 -forever -shared -nopw -quiet >/tmp/betsy_x11vnc.log 2>&1 &
    sleep 1
    nohup websockify --web=/usr/share/novnc/ 127.0.0.1:6080 127.0.0.1:5901 >/tmp/betsy_novnc.log 2>&1 &
    sleep 1

    echo "🌐 Launching non-headless Google Chrome on DISPLAY=:1 with VSiN & Pikkit login tabs..."
    DISPLAY=:1 nohup /usr/bin/google-chrome-stable \
      --user-data-dir="$TMP_PROFILE" \
      --profile-directory=Default \
      --no-first-run \
      --no-default-browser-check \
      --no-sandbox \
      --disable-dev-shm-usage \
      --window-size=1920,1080 \
      --window-position=0,0 \
      "https://vsin.com/login/" \
      "https://data.vsin.com/draftkings/betting-splits/" \
      "https://app.pikkit.com/" >/tmp/betsy_interactive_chrome.log 2>&1 &

    echo ""
    echo "=========================================================================="
    echo "✅ Non-headless Chrome + temporary loopback VNC is READY!"
    echo ""
    echo "1. Make sure your SSH session from your Mac has port-forwarding enabled:"
    echo "     ssh -i ~/.ssh/betsy_azure -L 6080:127.0.0.1:6080 -L 5901:127.0.0.1:5901 ubuntu@20.29.84.45"
    echo ""
    echo "2. Open this URL in Chrome/Safari on your Mac (zero VNC app install needed):"
    echo "     http://127.0.0.1:6080/vnc.html?autoconnect=true&resize=scale"
    echo "   (Or press Cmd+K in macOS Finder and connect to: vnc://127.0.0.1:5901 )"
    echo ""
    echo "3. Log into VSiN (Tab 1/2) and Pikkit (Tab 3) inside that Chrome window."
    echo ""
    echo "4. When signed in to both, run this here to close VNC, auto-extract cookies"
    echo "   & PIKKIT_SESSION_ID into .env, and start the 24/7 Playwright MCP daemon:"
    echo "     ${REPO_DIR}/setup_standalone_chrome_vnc.sh --finish-login"
    echo "=========================================================================="
    ;;

  --finish-login)
    ensure_persistent_profile_symlink
    ensure_xvfb_service

    echo "💾 Gracefully closing interactive Chrome window to flush cookies & localStorage..."
    pkill -TERM -f "google-chrome" 2>/dev/null || true
    sleep 3
    pkill -KILL -f "google-chrome" 2>/dev/null || true
    rm -f "$PERSISTENT_PROFILE/SingletonLock" "$PERSISTENT_PROFILE/SingletonCookie" "$PERSISTENT_PROFILE/SingletonSocket" 2>/dev/null || true

    echo "🔒 Shutting down temporary VNC / noVNC listeners (keeping DISPLAY=:1 active for non-headless Chrome)..."
    stop_vnc_listeners

    echo "⚙️ Configuring standalone .env settings (PLAYWRIGHT_PORT=${MCP_PORT}, DISABLE_VSIN_BACKGROUND_CRON=0)..."
    set_env_var "DISABLE_VSIN_BACKGROUND_CRON" "0"
    set_env_var "PLAYWRIGHT_PORT" "${MCP_PORT}"
    set_env_var "PLAYWRIGHT_MCP_PORT" "${MCP_PORT}"
    set_env_var "PLAYWRIGHT_BROWSER" "chrome"
    echo "chrome" > "/tmp/playwright_browser_flavor_${MCP_PORT}.txt"

    echo "🚀 Enabling persistent systemd service betsy-playwright.service (non-headless Chrome on :1, port ${MCP_PORT})..."
    sudo tee /etc/systemd/system/betsy-playwright.service >/dev/null << EOF
[Unit]
Description=Betsy Non-Headless Chrome Playwright MCP Server (Port ${MCP_PORT})
After=network-online.target betsy-xvfb.service
Requires=betsy-xvfb.service

[Service]
Type=simple
User=ubuntu
WorkingDirectory=${REPO_DIR}
Environment=DISPLAY=:1
Environment=PLAYWRIGHT_LINUX_PORT=${MCP_PORT}
Environment=PLAYWRIGHT_BROWSER=chrome
ExecStartPre=/bin/ln -sfn ${PERSISTENT_PROFILE} ${TMP_PROFILE}
ExecStart=/bin/bash ${REPO_DIR}/playwright_linux.sh --chrome --force
Restart=always
RestartSec=5
StandardOutput=append:/tmp/playwright_mcp_${MCP_PORT}.log
StandardError=append:/tmp/playwright_mcp_${MCP_PORT}.log

[Install]
WantedBy=multi-user.target
EOF
    sudo systemctl daemon-reload
    sudo systemctl enable --now betsy-playwright

    echo "⏳ Waiting for Playwright MCP on 127.0.0.1:${MCP_PORT}..."
    for _ in {1..30}; do
      if ss -tln 2>/dev/null | grep -q ":${MCP_PORT} "; then
        break
      fi
      sleep 1
    done

    echo "🔑 Extracting VSiN cookies & PIKKIT_SESSION_ID from authenticated Chrome profile..."
    "$PYTHON_BIN" - "$REPO_DIR" "$MCP_PORT" << 'PY'
import json
import pickle
import sys
import time
from pathlib import Path

repo_dir = Path(sys.argv[1]).resolve()
mcp_port = int(sys.argv[2])
sys.path.insert(0, str(repo_dir))

from playwright_mcp_driver import PlaywrightMCPDriver, sanitize_vsin_cookies
from refresh_pikkit_session import scan_for_session_id, update_session_id_in_env, verify_session_id

drv = PlaywrightMCPDriver(mcp_url=f"http://127.0.0.1:{mcp_port}/mcp", port=mcp_port, timeout=35.0)
try:
    # 1. Capture & persist VSiN cookies
    drv.get("https://data.vsin.com/draftkings/betting-splits/")
    time.sleep(3.0)
    raw_cookies = drv.get_cookies(["https://vsin.com", "https://www.vsin.com", "https://data.vsin.com"])
    clean_cookies = sanitize_vsin_cookies(raw_cookies or [])
    if clean_cookies:
        (repo_dir / "vsin_cookies.json").write_text(json.dumps(clean_cookies, indent=2), encoding="utf-8")
        with open(repo_dir / "vsin_cookies.pkl", "wb") as pf:
            pickle.dump(clean_cookies, pf)
        print(f"✅ Saved {len(clean_cookies)} VSiN cookie(s) to vsin_cookies.json & vsin_cookies.pkl.")
    else:
        print("⚠️ No VSiN cookies detected yet — re-run --login-mode if VSiN splits appear locked.")

    # 2. Capture, verify & persist PIKKIT_SESSION_ID into .env
    drv.get("https://app.pikkit.com/")
    time.sleep(4.0)
    pikkit_sid = scan_for_session_id(drv)
    if pikkit_sid:
        is_ok = verify_session_id(pikkit_sid)
        update_session_id_in_env(pikkit_sid)
        print(f"✅ Captured PIKKIT_SESSION_ID (verified={is_ok}) and saved to .env.")
    else:
        print("⚠️ Could not find 24-hex PIKKIT_SESSION_ID on app.pikkit.com — verify you are logged in on app.pikkit.com.")
finally:
    drv.quit()
PY

    echo "🔄 Restarting betsy-web so standalone 15-min scheduler picks up new cookies & PIKKIT_SESSION_ID..."
    sudo systemctl restart betsy-web || true
    echo ""
    echo "🎉 Standalone non-headless Chrome (port ${MCP_PORT}), VSiN cookies, and Pikkit session setup complete!"
    echo "   (Temporary VNC ports 5901/6080 are CLOSED. Re-open anytime with: $0 --login-mode)"
    ;;

  *)
    echo "Usage: $0 [--login-mode | --finish-login | --stop-vnc]" >&2
    exit 1
    ;;
esac
