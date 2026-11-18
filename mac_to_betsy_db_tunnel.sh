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
  # Ensure any hung remote port 15432 listener on betsy is freed before binding
  ssh -S none -o ControlMaster=no -o ClearAllForwardings=yes -o ConnectTimeout=8 betsy \
    "fuser -k ${TUNNEL_PORT}/tcp 2>/dev/null || true" >/dev/null 2>&1 || true

  ssh -N -S none \
    -o ControlMaster=no \
    -o ClearAllForwardings=yes \
    -o ExitOnForwardFailure=yes \
    -o ServerAliveInterval=30 \
    -o ServerAliveCountMax=3 \
    -o ConnectTimeout=10 \
    -R "127.0.0.1:${TUNNEL_PORT}:127.0.0.1:5432" \
    betsy >> "$LOG_FILE" 2>&1

  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Tunnel exited; reconnecting in 5s..." >> "$LOG_FILE"
  sleep 5
done
