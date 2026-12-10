#!/usr/bin/env bash
# enable_run_all_cron.sh
# Installs a clean 15-minute OS crontab job for run_all.py using git/betsy/.venv/bin/python,
# ensures DISABLE_VSIN_BACKGROUND_CRON=0 in .env / .env.local so Django's background
# scheduler also runs cleanly, and optionally runs one immediate cycle.
#
# Usage:
#   bash enable_run_all_cron.sh              # install cron + enable scheduler + run once now
#   bash enable_run_all_cron.sh --no-run-now # install cron + enable scheduler without immediate run
#   bash enable_run_all_cron.sh --standalone # also disable stale pg logical subscription betsy_data_sub

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=./betsy_venv_python.sh
source "${REPO_DIR}/betsy_venv_python.sh"

RUN_NOW=1
STANDALONE=0
for arg in "$@"; do
  case "$arg" in
    --no-run-now) RUN_NOW=0 ;;
    --standalone) STANDALONE=1 ;;
  esac
done

echo "Using Betsy venv Python: ${PYTHON_BIN}"

# 1. Flip DISABLE_VSIN_BACKGROUND_CRON=0 in .env and .env.local if present
for env_file in "${REPO_DIR}/.env" "${REPO_DIR}/.env.local"; do
  if [ -f "$env_file" ]; then
    if grep -q "^DISABLE_VSIN_BACKGROUND_CRON=" "$env_file"; then
      sed -i.bak 's/^DISABLE_VSIN_BACKGROUND_CRON=.*/DISABLE_VSIN_BACKGROUND_CRON=0/' "$env_file" && rm -f "${env_file}.bak"
    fi
    if grep -q "^VSIN_PAUSED=" "$env_file"; then
      sed -i.bak 's/^VSIN_PAUSED=.*/VSIN_PAUSED=0/' "$env_file" && rm -f "${env_file}.bak"
    fi
  fi
done

# 2. If --standalone is passed on a former replica (e.g. Lightsail while Cloudflare tunnel is paused),
# disable the stale pg logical subscription so local writes never collide.
if [ "$STANDALONE" -eq 1 ] && command -v psql >/dev/null 2>&1; then
  SUB_ACTIVE=$(psql -U postgres -h localhost -d sports -At -c "SELECT count(*) FROM pg_subscription WHERE subname = 'betsy_data_sub' AND subenabled = TRUE;" 2>/dev/null || echo "0")
  if [ "$SUB_ACTIVE" != "0" ]; then
    echo "Disabling stale logical subscription betsy_data_sub for standalone primary mode..."
    psql -U postgres -h localhost -d sports -c "ALTER SUBSCRIPTION betsy_data_sub DISABLE;" || true
  fi
fi

# 3. Install idempotent 15-minute crontab entries for run_all.py and betsy_watchdog.py --cron using git/betsy/.venv/bin/python
CRON_MARKER="# BETSY_RUN_ALL_15M"
CRON_LINE="*/15 * * * * cd ${REPO_DIR} && ${PYTHON_BIN} -u ${REPO_DIR}/run_all.py >> ${REPO_DIR}/run_all.log 2>&1 ${CRON_MARKER}"
WD_MARKER="# BETSY_WATCHDOG_15M"
WD_LINE="*/15 * * * * PATH=\"${REPO_DIR}/.venv/bin:${HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin\" cd ${REPO_DIR} && ${PYTHON_BIN} -u ${REPO_DIR}/betsy_watchdog.py --cron >> ${REPO_DIR}/betsy_watchdog.log 2>&1 ${WD_MARKER}"

EXISTING_CRON="$(crontab -l 2>/dev/null || true)"
FILTERED_CRON="$(printf '%s\n' "$EXISTING_CRON" | grep -v "${CRON_MARKER}" | grep -v "${REPO_DIR}/run_all.py" | grep -v "${WD_MARKER}" | grep -v "${REPO_DIR}/betsy_watchdog.py" || true)"
{
  if [ -n "$FILTERED_CRON" ]; then
    printf '%s\n' "$FILTERED_CRON"
  fi
  printf '%s\n' "$CRON_LINE"
  printf '%s\n' "$WD_LINE"
} | crontab -

echo "✅ Installed 15-minute crontab entries:"
crontab -l | grep -E "run_all\.py|betsy_watchdog\.py"

# 4. Restart betsy-web and install/enable/start betsy-slack-listener on Linux if systemd is present
if command -v systemctl >/dev/null 2>&1; then
  if systemctl list-unit-files betsy-web.service >/dev/null 2>&1; then
    sudo systemctl restart betsy-web || true
  fi
  if [ -f "${REPO_DIR}/betsy-slack-listener.service" ]; then
    sudo cp "${REPO_DIR}/betsy-slack-listener.service" /etc/systemd/system/betsy-slack-listener.service || true
    sudo systemctl daemon-reload || true
    sudo systemctl enable --now betsy-slack-listener || sudo systemctl restart betsy-slack-listener || true
    echo "✅ betsy-slack-listener status: $(systemctl is-active betsy-slack-listener 2>/dev/null || echo unknown)"
  fi
fi

# 5. Kick off one immediate cycle so feeds turn green right away
if [ "$RUN_NOW" -eq 1 ]; then
  echo "🚀 Running one immediate run_all.py cycle (logging to ${REPO_DIR}/run_all.log)..."
  nohup "${PYTHON_BIN}" -u "${REPO_DIR}/run_all.py" >> "${REPO_DIR}/run_all.log" 2>&1 &
  echo "✅ Started run_all.py in background (PID $!). Tail progress with: tail -f ${REPO_DIR}/run_all.log"
fi
