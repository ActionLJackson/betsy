#!/usr/bin/env bash
# mac_to_betsy_db_tunnel.sh
#
# Persistent, self-healing outbound reverse SSH tunnel from Mac Studio (127.0.0.1:5432)
# to Lightsail (127.0.0.1:15432) for PostgreSQL logical replication.
# Uses ClearAllForwardings=yes and ControlMaster=no so local port 5432 is never bound by SSH.

TUNNEL_PORT="${TUNNEL_PORT:-15432}"
LOG_FILE="/tmp/mac_to_betsy_db_tunnel.log"

echo "[$(date '+%Y-%m-%d %H:%M:%S')] Starting Mac Studio -> Lightsail Postgres reverse tunnel loop (remote port ${TUNNEL_PORT} -> local 5432)..." >> "$LOG_FILE"

while true; do
  # Force-free any stale sshd-session holding port 15432 on betsy before binding
  ssh -S none -o ControlMaster=no -o ClearAllForwardings=yes -o ConnectTimeout=8 betsy \
    "sudo fuser -k ${TUNNEL_PORT}/tcp 2>/dev/null || true" >/dev/null 2>&1 || true
  sleep 1

  ssh -N -S none \
    -o ControlMaster=no \
    -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=15 \
    -o ServerAliveCountMax=2 \
    -o TCPKeepAlive=yes \
    -o ConnectTimeout=10 \
    -R "127.0.0.1:${TUNNEL_PORT}:127.0.0.1:5432" \
    betsy >> "$LOG_FILE" 2>&1

  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Tunnel exited; reconnecting in 3s..." >> "$LOG_FILE"
  sleep 3
done
