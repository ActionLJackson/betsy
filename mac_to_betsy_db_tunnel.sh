#!/usr/bin/env bash
# mac_to_betsy_db_tunnel.sh
#
# Persistent, self-healing outbound reverse SSH tunnel from Mac Studio (127.0.0.1:5432)
# to Lightsail (127.0.0.1:15432) for PostgreSQL logical replication.
# Uses ClearAllForwardings=yes and ControlMaster=no so local port 5432 is never bound by SSH.

TUNNEL_PORT="${TUNNEL_PORT:-15432}"
OPS_TUNNEL_PORT="${OPS_TUNNEL_PORT:-18001}"
LOG_FILE="/tmp/mac_to_betsy_db_tunnel.log"

if [ "${CLOUDFLARE_PAUSED:-1}" != "0" ] && [ "${ENABLE_CLOUDFLARE:-0}" != "1" ]; then
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] PAUSED: Cloudflare Access SSH tunnel is paused (security hold). Set CLOUDFLARE_PAUSED=0 or ENABLE_CLOUDFLARE=1 to re-enable." | tee -a "$LOG_FILE"
  exit 0
fi

echo "[$(date '+%Y-%m-%d %H:%M:%S')] Starting Mac Studio -> Lightsail reverse tunnel loop (PG ${TUNNEL_PORT}->5432, Ops ${OPS_TUNNEL_PORT}->8001)..." >> "$LOG_FILE"

while true; do
  # Force-free any stale sshd-session holding port 15432 / 18001 on betsy before binding
  ssh -F /dev/null -S none -o ControlMaster=no -o ConnectTimeout=8 \
    -o StrictHostKeyChecking=no \
    -o "ProxyCommand=/opt/homebrew/bin/cloudflared access ssh --hostname %h" \
    -i "$HOME/.ssh/id_rsa" \
    ubuntu@ssh.gpt-bet.com \
    "sudo fuser -k ${TUNNEL_PORT}/tcp ${OPS_TUNNEL_PORT}/tcp 2>/dev/null || true" >/dev/null 2>&1 || true
  sleep 1

  ssh -N -F /dev/null -S none \
    -o ControlMaster=no \
    -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=15 \
    -o ServerAliveCountMax=2 \
    -o TCPKeepAlive=yes \
    -o ConnectTimeout=10 \
    -o StrictHostKeyChecking=no \
    -o "ProxyCommand=/opt/homebrew/bin/cloudflared access ssh --hostname %h" \
    -i "$HOME/.ssh/id_rsa" \
    -R "127.0.0.1:${TUNNEL_PORT}:127.0.0.1:5432" \
    -R "127.0.0.1:${OPS_TUNNEL_PORT}:127.0.0.1:8001" \
    ubuntu@ssh.gpt-bet.com >> "$LOG_FILE" 2>&1

  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Tunnel exited; reconnecting in 3s..." >> "$LOG_FILE"
  sleep 3
done
