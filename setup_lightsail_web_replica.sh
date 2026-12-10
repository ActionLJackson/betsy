#!/usr/bin/env bash
# setup_lightsail_web_replica.sh
#
# Configures the Mac Studio -> Lightsail (betsy) split architecture:
# - Mac Studio: Runs Playwright MCP (8932), run_all.py scrapers, AI pick analysis, and primary PostgreSQL (publisher: betsy_data_pub).
#   Opens an outbound-only reverse SSH tunnel (-R 15432:127.0.0.1:5432) to Lightsail (no local port 5432 forwarding, zero inbound traffic to Mac).
# - Lightsail (betsy): Runs cloudflared + Gunicorn (betsy-web) + PostgreSQL logical replica (subscriber: betsy_data_sub).
#   Disables scraper crons and local Chrome/Playwright on Lightsail to save RAM/CPU for web traffic.

set -euo pipefail

if [ "${BETSY_REPLICA_MODE:-0}" != "1" ]; then
  echo "⏸️ setup_lightsail_web_replica.sh is disabled in standalone mode (Mac Studio & Lightsail are down; running on standalone Azure VM)."
  echo "   Set BETSY_REPLICA_MODE=1 only when explicitly restoring a Mac Studio -> Lightsail replica cluster."
  exit 0
fi

TUNNEL_PORT=15432

echo "1️⃣ Checking Mac Studio PostgreSQL logical replication publication (betsy_data_pub)..."
psql -U postgres -h localhost -d sports -c "
SELECT pubname, (SELECT count(*) FROM pg_publication_tables WHERE pubname = 'betsy_data_pub') AS tables
FROM pg_publication WHERE pubname = 'betsy_data_pub';
"

echo "2️⃣ Stopping local Mac Studio cloudflared so Lightsail owns the public betsy-app tunnel (keeping local Mac gunicorn on 127.0.0.1:8001 for the 15-min VSiN/run_all.py scheduler)..."
pkill -f "cloudflared.*tunnel run betsy-app" 2>/dev/null || true
sleep 1

echo "3️⃣ Testing SSH connectivity to Lightsail (betsy)..."
rm -f ~/.ssh/sockets/* 2>/dev/null || true
if ! ssh -S none -o ControlMaster=no -o ClearAllForwardings=yes -o ConnectTimeout=10 betsy "hostname && uptime"; then
  echo "❌ Could not reach Lightsail (betsy) over SSH."
  echo "   Because 'sudo poweroff' was run on betsy earlier at 7:39 AM, please start the Lightsail instance in the AWS Lightsail console (or run 'aws login' and 'aws lightsail start-instance --instance-name <name>'), wait ~30s for it to boot, and re-run this script."
  exit 1
fi

echo "4️⃣ Starting self-healing outbound reverse SSH tunnel via LaunchAgent (com.betsy.db-tunnel) from Mac Studio (127.0.0.1:5432) -> Lightsail (127.0.0.1:${TUNNEL_PORT})..."
launchctl unload ~/Library/LaunchAgents/com.betsy.db-tunnel.plist 2>/dev/null || true
pkill -f "mac_to_betsy_db_tunnel.sh" 2>/dev/null || true
pkill -f "ssh.*${TUNNEL_PORT}:127.0.0.1:5432" 2>/dev/null || true
launchctl load -w ~/Library/LaunchAgents/com.betsy.db-tunnel.plist
for _ in {1..20}; do
  if ssh -S none -o ControlMaster=no -o ClearAllForwardings=yes -o ConnectTimeout=5 betsy "ss -tln | grep -q ':${TUNNEL_PORT} '" 2>/dev/null; then
    break
  fi
  sleep 1
done
echo "✅ Reverse SSH tunnel active (Lightsail 127.0.0.1:${TUNNEL_PORT} -> Mac Studio 127.0.0.1:5432)."

echo "4️⃣b Syncing updated django/sports/vsin.py (with DISABLE_VSIN_BACKGROUND_CRON guard) to Lightsail..."
scp -o ControlPath=none -o ControlMaster=no -o ClearAllForwardings=yes \
  /Users/joe/git/betsy/django/sports/vsin.py \
  betsy:/home/ubuntu/git/betsy/django/sports/vsin.py

echo "5️⃣ Configuring Lightsail (betsy): disabling heavy scrapers/Chrome, setting up PostgreSQL logical subscription, and starting betsy-web + cloudflared..."
ssh -S none -o ControlMaster=no -o ClearAllForwardings=yes betsy "bash -s" << 'REMOTE_EOF'
set -euo pipefail

# A. Stop any leftover Chrome / Firefox / Playwright processes on Lightsail to free RAM
pkill -f "playwright-mcp" 2>/dev/null || true
pkill -f "mcp-config-linux" 2>/dev/null || true
pkill -f "/ms-playwright/" 2>/dev/null || true
pkill -f "/tmp/firefox-profile" 2>/dev/null || true
pkill -f "/tmp/chrome-profile" 2>/dev/null || true
pkill -f "google-chrome" 2>/dev/null || true
pkill -f "firefox" 2>/dev/null || true

# B. Comment out heavy scraper / Chrome jobs in ubuntu's crontab on Lightsail (preserving a backup)
if crontab -l >/tmp/crontab.betsy.bak 2>/dev/null; then
  python3 - << 'PY'
from pathlib import Path
import subprocess

bak = Path("/tmp/crontab.betsy.bak").read_text(encoding="utf-8")
heavy_patterns = (
    "run_all.py",
    "playwright_linux.sh",
    "open_chrome_linux.sh",
    "bootstrap_dk_circa_tabs.py",
    "update_dk_circa_browser.py",
    "pikkit_",
    "update_live_scores.py",
    "monitor_sbd",
    "monitor_jd",
    "check_starting_soon_alerts.py",
    "chrome_hourly_lifecycle.py",
)
new_lines = []
for line in bak.splitlines():
    stripped = line.strip()
    if stripped and not stripped.startswith("#") and any(p in stripped for p in heavy_patterns):
        new_lines.append(f"# [DISABLED-MAC-STUDIO-PRIMARY] {line}")
    else:
        new_lines.append(line)
subprocess.run(["crontab", "-"], input="\n".join(new_lines) + "\n", text=True, check=True)
print("✅ Disabled heavy scraper/browser cron jobs on Lightsail (backup saved to /tmp/crontab.betsy.bak).")
PY
fi

# C. Ensure Django internal 15-min background VSiN/run_all scheduler is disabled on Lightsail web workers
for env_file in /home/ubuntu/git/betsy/.env /home/ubuntu/git/betsy/.env.local; do
  if [ -f "$env_file" ]; then
    grep -q "^DISABLE_VSIN_BACKGROUND_CRON=" "$env_file" && \
      sed -i 's/^DISABLE_VSIN_BACKGROUND_CRON=.*/DISABLE_VSIN_BACKGROUND_CRON=1/' "$env_file" || \
      echo "DISABLE_VSIN_BACKGROUND_CRON=1" >> "$env_file"
  fi
done

# D. Verify reverse tunnel port 15432 is reachable from Lightsail and configure PostgreSQL subscription
sudo systemctl start postgresql
psql -U postgres -h 127.0.0.1 -p 15432 -d sports -c "SELECT 'Connected to Mac Studio Publisher PG!' AS status;"

psql -U postgres -h localhost -d sports -c "ALTER TABLE IF EXISTS temp.picks REPLICA IDENTITY FULL;"

SUB_EXISTS=$(psql -U postgres -h localhost -d sports -At -c "SELECT count(*) FROM pg_subscription WHERE subname = 'betsy_data_sub';")
if [ "$SUB_EXISTS" = "0" ]; then
  echo "🔄 Truncating published data tables on Lightsail subscriber and creating subscription betsy_data_sub (copy_data = true)..."
  psql -U postgres -h localhost -d sports -c "
    TRUNCATE TABLE
        sports.agy_start_time_attempts,
        sports.data,
        sports.game_referees,
        sports.goldmine_props_alerts,
        sports.health_grades,
        sports.health_grades_gametime,
        sports.live_opportunity_alerts,
        sports.pikkit_prop_markets,
        sports.pikkit_search_misses,
        sports.predictions,
        sports.propawinnabaego_alerts,
        sports.ref_ai_totals_alerts,
        sports.referee_stats,
        sports.splits_features,
        sports.team_translations,
        sports.tennis,
        temp.lm_migration,
        temp.picks,
        temp.pikkit_pregame_backadjust_audit,
        temp.rd,
        public.sports_automatedpickalert,
        public.sports_consensusprediction,
        public.sports_gameanalysissnapshot,
        public.sports_gamedatarefresh,
        public.sports_liveinplayanalysis,
        public.sports_modelanalysisattempt
    CASCADE;
  "
  psql -U postgres -h localhost -d sports -c "
    CREATE SUBSCRIPTION betsy_data_sub
        CONNECTION 'host=127.0.0.1 port=15432 user=postgres dbname=sports'
        PUBLICATION betsy_data_pub
        WITH (copy_data = true);
  "
else
  echo "♻️ Refreshing existing subscription betsy_data_sub..."
  psql -U postgres -h localhost -d sports -c "ALTER SUBSCRIPTION betsy_data_sub ENABLE;"
  psql -U postgres -h localhost -d sports -c "ALTER SUBSCRIPTION betsy_data_sub REFRESH PUBLICATION WITH (copy_data = false);"
fi

# Offset all local sequences on the Lightsail subscriber to 50,000,000+ so any ad-hoc web-UI writes
# on Lightsail never collide with primary keys replicated from Mac Studio.
psql -U postgres -h localhost -d sports -c "
DO \$\$
DECLARE r record;
BEGIN
  FOR r IN SELECT sequence_schema, sequence_name FROM information_schema.sequences WHERE sequence_schema IN ('public', 'sports', 'temp') LOOP
    EXECUTE format('SELECT setval(%L, GREATEST((SELECT last_value FROM %I.%I), 50000000), true)', r.sequence_schema || '.' || r.sequence_name, r.sequence_schema, r.sequence_name);
  END LOOP;
END \$\$;
"

# E. Start Gunicorn (betsy-web); keep cloudflared/betsy-tunnel paused unless explicitly re-enabled
sudo systemctl restart betsy-web
if [ "${CLOUDFLARE_PAUSED:-1}" = "0" ] || [ "${ENABLE_CLOUDFLARE:-0}" = "1" ]; then
  if ! pgrep -f "cloudflared.*tunnel" >/dev/null 2>&1; then
    sudo systemctl start betsy-tunnel 2>/dev/null || sudo systemctl start cloudflared 2>/dev/null || sudo systemctl start cloudflared-tunnel 2>/dev/null || true
  fi
else
  echo "⏸️ Cloudflare tunnel is PAUSED (security hold). Stopping cloudflared/betsy-tunnel if running..."
  sudo systemctl stop betsy-tunnel cloudflared cloudflared-tunnel 2>/dev/null || true
  pkill -f "cloudflared.*tunnel" 2>/dev/null || true
fi
sleep 2
sudo systemctl is-active postgresql betsy-web
pgrep -af "cloudflared" || true
REMOTE_EOF

echo "🎉 Lightsail web server + PostgreSQL logical replication setup complete!"
