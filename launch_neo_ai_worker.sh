#!/usr/bin/env bash
# launch_neo_ai_worker.sh
# Manages the opportunistic MacBook Neo AI Inference Worker LaunchAgent.
# Does NOT use caffeinate so Neo sleeps normally when the lid closes and
# automatically resumes helping when awake/online.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$SCRIPT_DIR"
PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
WORKER_SCRIPT="${REPO_DIR}/neo_ai_worker.py"
LOG_FILE="${REPO_DIR}/neo_ai_worker.log"
LABEL="com.betsy.neo-ai-worker"
PLIST_PATH="${HOME}/Library/LaunchAgents/${LABEL}.plist"
UID_NUM="$(id -u)"
DOMAIN_TARGET="gui/${UID_NUM}"
SERVICE_TARGET="${DOMAIN_TARGET}/${LABEL}"

if [ ! -x "$PYTHON_BIN" ]; then
  echo "Error: Python virtualenv binary not found at $PYTHON_BIN" >&2
  exit 1
fi

write_plist() {
  mkdir -p "$(dirname "$PLIST_PATH")"
  cat > "$PLIST_PATH" << PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>-u</string>
    <string>${WORKER_SCRIPT}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${REPO_DIR}</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ProcessType</key>
  <string>Background</string>
  <key>ThrottleInterval</key>
  <integer>10</integer>
  <key>StandardOutPath</key>
  <string>${LOG_FILE}</string>
  <key>StandardErrorPath</key>
  <string>${LOG_FILE}</string>
</dict>
</plist>
PLIST_EOF
}

is_agent_loaded() {
  launchctl print "$SERVICE_TARGET" >/dev/null 2>&1
}

start_agent() {
  if [ ! -f "$PLIST_PATH" ]; then
    write_plist
  fi
  if is_agent_loaded; then
    launchctl kickstart -k "$SERVICE_TARGET" 2>/dev/null || true
  else
    launchctl bootstrap "$DOMAIN_TARGET" "$PLIST_PATH" 2>/dev/null || launchctl load -w "$PLIST_PATH"
  fi
  sleep 1
  echo "Started ${LABEL}."
}

stop_agent() {
  if is_agent_loaded; then
    launchctl bootout "$SERVICE_TARGET" 2>/dev/null || launchctl unload -w "$PLIST_PATH" 2>/dev/null || true
  fi
  pkill -f "neo_ai_worker\.py" 2>/dev/null || true
  sleep 1
  echo "Stopped ${LABEL}."
}

install_agent() {
  write_plist
  if is_agent_loaded; then
    launchctl bootout "$SERVICE_TARGET" 2>/dev/null || launchctl unload -w "$PLIST_PATH" 2>/dev/null || true
    sleep 1
  fi
  launchctl bootstrap "$DOMAIN_TARGET" "$PLIST_PATH" 2>/dev/null || launchctl load -w "$PLIST_PATH"
  sleep 1
  echo "Installed and started LaunchAgent: ${PLIST_PATH}"
}

uninstall_agent() {
  stop_agent
  rm -f "$PLIST_PATH"
  echo "Uninstalled LaunchAgent: ${PLIST_PATH}"
}

show_status() {
  echo "LaunchAgent Plist: ${PLIST_PATH} ($( [ -f "$PLIST_PATH" ] && echo 'present' || echo 'missing' ))"
  if is_agent_loaded; then
    echo "Launchctl Status:  LOADED (${SERVICE_TARGET})"
    launchctl print "$SERVICE_TARGET" 2>/dev/null | grep -E 'state =|pid =|last exit code =' | sed 's/^/  /' || true
  else
    echo "Launchctl Status:  NOT LOADED"
  fi
  echo ""
  "$PYTHON_BIN" "$WORKER_SCRIPT" --status
}

show_logs() {
  if [ -f "$LOG_FILE" ]; then
    tail -n 60 "$LOG_FILE"
  else
    echo "Log file does not exist yet: ${LOG_FILE}"
  fi
}

ACTION="${1:-status}"
case "$ACTION" in
  install-agent|install)
    install_agent
    ;;
  uninstall-agent|uninstall)
    uninstall_agent
    ;;
  start)
    start_agent
    ;;
  stop)
    stop_agent
    ;;
  restart)
    stop_agent
    start_agent
    ;;
  status)
    show_status
    ;;
  logs|log)
    show_logs
    ;;
  *)
    echo "Usage: $0 {install-agent|uninstall-agent|start|stop|restart|status|logs}" >&2
    exit 2
    ;;
esac
