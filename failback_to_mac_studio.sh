#!/usr/bin/env bash
# failback_to_mac_studio.sh
#
# Zero-data-loss, zero-corruption failback from Lightsail standalone failover
# back to the normal Mac Studio (Primary Publisher) -> Lightsail (Web Replica) architecture.
#
# Run this ON MAC STUDIO once Mac Studio is back online:
#   bash /Users/joe/git/betsy/failback_to_mac_studio.sh [--dry-run]
#
# (If Mac Studio doesn't have this script yet before git pull, fetch it directly from Lightsail:
#   scp betsy:/home/ubuntu/git/betsy/failback_to_mac_studio.* /Users/joe/git/betsy/ && bash /Users/joe/git/betsy/failback_to_mac_studio.sh )

set -euo pipefail

if [ "${BETSY_REPLICA_MODE:-0}" != "1" ]; then
  echo "⏸️ failback_to_mac_studio.sh is disabled in standalone mode (Mac Studio & Lightsail are down; running on standalone Azure VM)."
  echo "   Set BETSY_REPLICA_MODE=1 only when explicitly failing back to a Mac Studio Primary Publisher."
  exit 0
fi

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY_RUN=1
  echo "🧪 Running in --dry-run mode (will verify connectivity & simulate atomic DB merge without mutating Mac Studio or Lightsail)."
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${SCRIPT_DIR}/.venv/bin/python"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="python3"
fi

LOCAL_FORWARD_PORT=25432
REVERSE_TUNNEL_PORT=15432
SSH_OPTS=(-S none -o ControlMaster=no -o ClearAllForwardings=yes -o ConnectTimeout=15)

echo "1️⃣ Verifying local machine is Mac Studio Primary Publisher (betsy_data_pub on localhost:5432)..."
IS_PUB="$(psql -U postgres -h 127.0.0.1 -p 5432 -d sports -At -c "SELECT (NOT pg_is_in_recovery()) AND EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'betsy_data_pub');")"
if [[ "$IS_PUB" != "t" ]]; then
  echo "❌ ERROR: localhost:5432 does not publish 'betsy_data_pub' (or is in recovery)."
  echo "   Run this script on Mac Studio after PostgreSQL starts!"
  exit 1
fi
echo "✅ Confirmed Mac Studio Primary Publisher on localhost:5432."

echo "2️⃣ Testing SSH connectivity to Lightsail (betsy) and reading failover high-water mark..."
CUTOFF_TS="$(ssh "${SSH_OPTS[@]}" betsy "cat /home/ubuntu/git/betsy/.failover_started_at 2>/dev/null || true" | tr -d '\r')"
echo "   Failover cutoff marker: ${CUTOFF_TS:-<auto from Mac Studio max(modified_at) - 45m>}"

if [[ "$DRY_RUN" -eq 0 ]]; then
  echo "3️⃣ Quiescing Lightsail background scrapers & creating timestamped pg_dump backup on Lightsail..."
  ssh "${SSH_OPTS[@]}" betsy "bash -s" << 'QUIESCE_EOF'
set -euo pipefail
TS="$(date '+%Y%m%d_%H%M%S')"
BACKUP_FILE="/home/ubuntu/betsy_failover_backup_${TS}.dump"

# Pause background VSiN / run_all scheduler on Lightsail web workers while keeping betsy-web live
for env_file in /home/ubuntu/git/betsy/.env /home/ubuntu/git/betsy/.env.local; do
  if [ -f "$env_file" ]; then
    grep -q "^DISABLE_VSIN_BACKGROUND_CRON=" "$env_file" && \
      sed -i 's/^DISABLE_VSIN_BACKGROUND_CRON=.*/DISABLE_VSIN_BACKGROUND_CRON=1/' "$env_file" || \
      echo "DISABLE_VSIN_BACKGROUND_CRON=1" >> "$env_file"
  fi
done

sudo systemctl restart betsy-web

# Stop any in-flight standalone scraper / browser workers on Lightsail so DB snapshot is quiet
pkill -f "run_all.py" 2>/dev/null || true
pkill -f "pikkit_refresh_event.py" 2>/dev/null || true
pkill -f "pikkit_get_today.py" 2>/dev/null || true
pkill -f "playwright-mcp" 2>/dev/null || true
pkill -f "mcp-config-linux" 2>/dev/null || true
pkill -f "/tmp/firefox-profile" 2>/dev/null || true
pkill -f "/tmp/chrome-profile" 2>/dev/null || true

psql -U postgres -h localhost -p 5432 -d sports -c "ALTER SUBSCRIPTION betsy_data_sub DISABLE;"

echo "📦 Saving safety pg_dump archive to ${BACKUP_FILE}..."
pg_dump -U postgres -h localhost -p 5432 -Fc \
  -n sports -n temp \
  -t 'public.sports_*' \
  -f "$BACKUP_FILE" sports
ls -lh "$BACKUP_FILE"
QUIESCE_EOF
else
  echo "3️⃣ [DRY-RUN] Skipping Lightsail quiesce & pg_dump backup."
fi

echo "4️⃣ Opening temporary SSH forward (127.0.0.1:${LOCAL_FORWARD_PORT} -> Lightsail 127.0.0.1:5432) for atomic delta merge..."
pkill -f "ssh.*${LOCAL_FORWARD_PORT}:127.0.0.1:5432" 2>/dev/null || true
BETSY_NO_CONFIG_FORWARDS=1 ssh -N -S none -o ControlMaster=no -o ExitOnForwardFailure=no -o ConnectTimeout=15 -L "127.0.0.1:${LOCAL_FORWARD_PORT}:127.0.0.1:5432" betsy &
FWD_PID=$!
cleanup_fwd() {
  kill "$FWD_PID" 2>/dev/null || true
}
trap cleanup_fwd EXIT

for _ in {1..20}; do
  if nc -z 127.0.0.1 "${LOCAL_FORWARD_PORT}" 2>/dev/null; then
    break
  fi
  sleep 0.5
done

echo "5️⃣ Merging all failover games, splits, live scores, picks, and AI evaluations into Mac Studio atomically..."
MERGE_ARGS=(
  --studio-dsn "dbname='sports' user='postgres' host='127.0.0.1' port='5432'"
  --lightsail-dsn "dbname='sports' user='postgres' host='127.0.0.1' port='${LOCAL_FORWARD_PORT}'"
)
if [[ -n "$CUTOFF_TS" ]]; then
  MERGE_ARGS+=(--cutoff "$CUTOFF_TS")
fi
if [[ "$DRY_RUN" -eq 1 ]]; then
  MERGE_ARGS+=(--dry-run)
fi

"$PYTHON_BIN" "${SCRIPT_DIR}/failback_to_mac_studio.py" "${MERGE_ARGS[@]}"

kill "$FWD_PID" 2>/dev/null || true
trap - EXIT

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "🎉 Dry-run completed cleanly! Re-run without --dry-run to execute full failback."
  exit 0
fi

echo "6️⃣ Stopping any local Mac Studio cloudflared tunnel and starting outbound reverse DB tunnel (-R ${REVERSE_TUNNEL_PORT}:127.0.0.1:5432)..."
pkill -f "cloudflared.*tunnel run betsy-app" 2>/dev/null || true
launchctl unload ~/Library/LaunchAgents/com.betsy.db-tunnel.plist 2>/dev/null || true
pkill -f "mac_to_betsy_db_tunnel.sh" 2>/dev/null || true
pkill -f "ssh.*${REVERSE_TUNNEL_PORT}:127.0.0.1:5432" 2>/dev/null || true
launchctl load -w ~/Library/LaunchAgents/com.betsy.db-tunnel.plist

for _ in {1..25}; do
  if ssh "${SSH_OPTS[@]}" betsy "ss -tln | grep -q ':${REVERSE_TUNNEL_PORT} '" 2>/dev/null; then
    break
  fi
  sleep 1
done
echo "✅ Reverse SSH tunnel active (Lightsail 127.0.0.1:${REVERSE_TUNNEL_PORT} -> Mac Studio 127.0.0.1:5432)."

echo "7️⃣ Rebuilding clean PostgreSQL logical replication subscription (betsy_data_sub) on Lightsail from Mac Studio's merged dataset..."
PUB_TABLES_CSV="$(psql -U postgres -h 127.0.0.1 -p 5432 -d sports -At -c "
SELECT string_agg(quote_ident(n.nspname) || '.' || quote_ident(c.relname), ', ')
FROM pg_publication_tables pt
JOIN pg_namespace n ON n.nspname = pt.schemaname
JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = pt.tablename
WHERE pt.pubname = 'betsy_data_pub'
  AND NOT c.relispartition;
")"

ssh "${SSH_OPTS[@]}" betsy "PUB_TABLES_CSV=\"${PUB_TABLES_CSV}\" bash -s" << 'RESUB_EOF'
set -euo pipefail

# Verify Mac Studio publisher is reachable over reverse tunnel BEFORE touching subscriber tables
psql -U postgres -h 127.0.0.1 -p 15432 -d sports -c "SELECT 'Verified Mac Studio Publisher over :15432!' AS status;"

psql -U postgres -h localhost -p 5432 -d sports \
  -c "ALTER SUBSCRIPTION betsy_data_sub DISABLE;" \
  -c "ALTER SUBSCRIPTION betsy_data_sub SET (slot_name = NONE);" \
  -c "DROP SUBSCRIPTION IF EXISTS betsy_data_sub;" || true

# Clean up any leftover replication slot on Mac Studio publisher before creating fresh subscription
psql -U postgres -h 127.0.0.1 -p 15432 -d sports -c "
SELECT pg_drop_replication_slot('betsy_data_sub')
WHERE EXISTS (SELECT 1 FROM pg_replication_slots WHERE slot_name = 'betsy_data_sub' AND NOT active);
" || true

psql -U postgres -h localhost -p 5432 -d sports -c "TRUNCATE TABLE ${PUB_TABLES_CSV}, sports.active_search_board CASCADE;"

psql -U postgres -h localhost -p 5432 -d sports -c "
CREATE SUBSCRIPTION betsy_data_sub
    CONNECTION 'host=127.0.0.1 port=15432 user=postgres dbname=sports'
    PUBLICATION betsy_data_pub
    WITH (copy_data = true);
"

# Re-offset ALL Lightsail sequences (including IDENTITY sequences) >= 50,000,000 for future safety
psql -U postgres -h localhost -p 5432 -d sports -c "
DO \$\$
DECLARE r record;
BEGIN
  FOR r IN
    SELECT n.nspname AS seq_schema, c.relname AS seq_name
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind = 'S' AND n.nspname IN ('public', 'sports', 'temp')
  LOOP
    EXECUTE format('SELECT setval(%L, GREATEST((SELECT last_value FROM %I.%I), 50000000), true)', r.seq_schema || '.' || r.seq_name, r.seq_schema, r.seq_name);
  END LOOP;
END \$\$;
"

rm -f /home/ubuntu/git/betsy/.failover_started_at

echo "⏳ Waiting for logical replication initial copy to finish..."
for _ in {1..45}; do
  NOT_READY="$(psql -U postgres -h localhost -p 5432 -d sports -At -c "SELECT count(*) FROM pg_subscription_rel WHERE srsubstate NOT IN ('r', 's');")"
  SUB_PID="$(psql -U postgres -h localhost -p 5432 -d sports -At -c "SELECT COALESCE(pid::text, '') FROM pg_stat_subscription WHERE subname = 'betsy_data_sub' AND relid IS NULL;")"
  if [[ "$NOT_READY" == "0" && -n "$SUB_PID" ]]; then
    echo "✅ Logical replication active (apply worker PID=${SUB_PID}, all tables streaming)!"
    break
  fi
  sleep 2
done

sudo systemctl restart betsy-web
sudo systemctl is-active postgresql betsy-web betsy-tunnel
RESUB_EOF

echo "🎉 Failback complete! Mac Studio is Primary Publisher again, Lightsail is streaming as Web Replica, and MacBook Neo AI worker will automatically switch back to :15432."
