#!/usr/bin/env bash
# launch_mac_mini_agy_worker.sh
# Sets up & manages a locked-down outbound-only SSH tunnel + Mac Mini agy overflow worker
# connecting to the standalone Azure VM's PostgreSQL (127.0.0.1:5432) over SSH port forwarding.
#
# Security model:
#   - Zero open inbound ports on the Mac Mini or home router (outbound SSH only).
#   - Dedicated Ed25519 key (~/.ssh/id_ed25519_betsy_agy_tunnel) intended to be restricted on the
#     Azure VM's ~/.ssh/authorized_keys with:
#       restrict,port-forwarding,permitopen="127.0.0.1:5432" <pubkey>
#     so the tunnel key has ZERO shell access and can ONLY forward loopback Postgres :5432.
#   - Runs strictly `agy` providers (gemini, gpt_oss) using atomic PostgreSQL claiming, so the
#     Azure VM and Mac Mini never duplicate work and the Azure VM seamlessly handles everything
#     if the Mac Mini sleeps or disconnects.
#
# Usage:
#   bash launch_mac_mini_agy_worker.sh init-key
#   BETSY_WORKER_SSH_HOST="ubuntu@<azure-vm-ip>" bash launch_mac_mini_agy_worker.sh install
#   bash launch_mac_mini_agy_worker.sh status|logs|start|stop|restart|uninstall

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$SCRIPT_DIR"
PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
WORKER_SCRIPT="${REPO_DIR}/neo_ai_worker.py"
LOG_FILE="${REPO_DIR}/mac_mini_agy_worker.log"
LABEL="com.betsy.mac-mini-agy-worker"
PLIST_PATH="${HOME}/Library/LaunchAgents/${LABEL}.plist"
KEY_PATH="${BETSY_WORKER_SSH_KEY:-${HOME}/.ssh/id_ed25519_betsy_agy_tunnel}"
SSH_HOST="${BETSY_WORKER_SSH_HOST:-}"
LOCAL_PORT="${BETSY_WORKER_LOCAL_PORT:-15432}"
REMOTE_PORT="${BETSY_WORKER_REMOTE_DB_PORT:-5432}"
UID_NUM="$(id -u)"
DOMAIN_TARGET="gui/${UID_NUM}"
SERVICE_TARGET="${DOMAIN_TARGET}/${LABEL}"

# Load BETSY_WORKER_SSH_HOST from .env/.env.local if not passed on CLI
if [ -z "$SSH_HOST" ]; then
  for env_f in "${REPO_DIR}/.env.local" "${REPO_DIR}/.env"; do
    if [ -f "$env_f" ]; then
      val=$(grep -E '^[[:space:]]*(export[[:space:]]+)?BETSY_WORKER_SSH_HOST=' "$env_f" | tail -n 1 | cut -d= -f2- | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//")
      if [ -n "$val" ]; then
        SSH_HOST="$val"
        break
      fi
    fi
  done
fi

init_key() {
  mkdir -p "${HOME}/.ssh"
  chmod 700 "${HOME}/.ssh"
  if [ ! -f "$KEY_PATH" ]; then
    ssh-keygen -t ed25519 -N "" -C "betsy-mac-mini-agy-tunnel" -f "$KEY_PATH"
    chmod 600 "$KEY_PATH"
    chmod 644 "${KEY_PATH}.pub"
  else
    echo "Key already exists at ${KEY_PATH}"
  fi
  echo ""
  echo "=== Add this EXACT restricted line to ~/.ssh/authorized_keys on the Azure VM ==="
  printf 'restrict,port-forwarding,permitopen="127.0.0.1:%s" %s\n' "$REMOTE_PORT" "$(cat "${KEY_PATH}.pub")"
  echo "================================================================================"
  echo "(That key grants ZERO shell/command access on the Azure VM — loopback Postgres tunnel only.)"
}

write_plist() {
  if [ ! -x "$PYTHON_BIN" ]; then
    echo "Error: Python virtualenv binary not found at $PYTHON_BIN" >&2
    exit 1
  fi
  if [ -z "$SSH_HOST" ]; then
    echo "Error: Set BETSY_WORKER_SSH_HOST (e.g. BETSY_WORKER_SSH_HOST=ubuntu@<azure-vm-ip>) before installing." >&2
    exit 1
  fi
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
    <string>--standalone-primary</string>
    <string>--agy-only</string>
    <string>--ssh-host</string>
    <string>${SSH_HOST}</string>
    <string>--ssh-key</string>
    <string>${KEY_PATH}</string>
    <string>--primary-port</string>
    <string>${LOCAL_PORT}</string>
    <string>--remote-port</string>
    <string>${REMOTE_PORT}</string>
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
  pkill -f "neo_ai_worker\.py.*--agy-only" 2>/dev/null || true
  sleep 1
  echo "Stopped ${LABEL}."
}

install_agent() {
  if [ ! -f "$KEY_PATH" ]; then
    init_key
  fi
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
  echo "Tunnel Key:        ${KEY_PATH} ($( [ -f "$KEY_PATH" ] && echo 'present' || echo 'missing' ))"
  echo "Azure SSH Target:  ${SSH_HOST:-<unset>}"
  if is_agent_loaded; then
    echo "Launchctl Status:  LOADED (${SERVICE_TARGET})"
    launchctl print "$SERVICE_TARGET" 2>/dev/null | grep -E 'state =|pid =|last exit code =' | sed 's/^/  /' || true
  else
    echo "Launchctl Status:  NOT LOADED"
  fi
  echo ""
  "$PYTHON_BIN" "$WORKER_SCRIPT" --status --standalone-primary --primary-port "$LOCAL_PORT"
}

show_logs() {
  if [ -f "$LOG_FILE" ]; then
    tail -n 60 "$LOG_FILE"
  else
    echo "Log file does not exist yet: ${LOG_FILE}"
  fi
}

case "${1:-status}" in
  init-key|print-key) init_key ;;
  install)            install_agent ;;
  start)              start_agent ;;
  stop)               stop_agent ;;
  restart)            stop_agent; start_agent ;;
  uninstall)          uninstall_agent ;;
  status)             show_status ;;
  logs)               show_logs ;;
  *)
    echo "Usage: $0 {init-key|install|start|stop|restart|uninstall|status|logs}" >&2
    exit 2
    ;;
esac
