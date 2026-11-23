#!/usr/bin/env bash
# playwright_studio_cluster.sh
#
# Launches and supervises a 5-server Metal-GPU-accelerated Playwright MCP cluster on Mac Studio:
#   - Port 8932 (Headed VSiN #1 — PickAlerts): Dedicated to DK & Circa browser tabs (update_dk_circa_browser.py)
#   - Port 8935 (Headless VSiN #2 — PickAlerts-VSiN2): Dedicated to VSiN ProPicks & JD NHL (vsin.py, monitor_jd.py)
#   - Port 8931 (Headless #1 — WallSt-Headless): Dedicated primary for SICScore / Dr. Chao (sicscore_picks.py)
#   - Port 8936 (Headless #2 — WallSt-Headless-2): Dedicated primary for TheRx Forum (get_rxforum.py)
#   - Port 8937 (Headless #3 — WallSt-Headless-3): Dedicated primary for Somich & overflow headless scrapers
#
# Every server runs in its own self-healing supervisor loop with --shared-browser-context and Apple Metal GPU acceleration.

set -u

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFG_DIR="${REPO_DIR}/mcp_configs"
STEALTH_JS="${REPO_DIR}/stealth.js"
PRELOAD_CJS="${CFG_DIR}/mcp-preload-metal.cjs"
PROFILE_ROOT="/Users/joe/.betsy-gemini-chrome"

mkdir -p "$CFG_DIR" "$PROFILE_ROOT"

export NODE_OPTIONS="${NODE_OPTIONS:+$NODE_OPTIONS }--require ${PRELOAD_CJS}"

PORTS=(8932 8935 8931 8936 8937)
SUPERVISOR_PIDS=()

write_mcp_config() {
  local out_file="$1"
  local profile_dir="$2"
  local headless_bool="$3"
  mkdir -p "$profile_dir"
  cat > "$out_file" <<EOF
{
  "sharedBrowserContext": true,
  "browser": {
    "browserName": "chromium",
    "userDataDir": "${profile_dir}",
    "launchOptions": {
      "executablePath": "/Applications/Chrome.app/Contents/MacOS/Google Chrome",
      "headless": ${headless_bool},
      "args": [
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
        "--use-angle=metal",
        "--enable-gpu-rasterization",
        "--enable-zero-copy",
        "--ignore-gpu-blocklist",
        "--enable-accelerated-2d-canvas"
      ],
      "ignoreDefaultArgs": [
        "--enable-automation",
        "--enable-unsafe-swiftshader",
        "--use-mock-keychain",
        "--password-store=basic",
        "--disable-sync",
        "--disable-component-extensions-with-background-pages",
        "--disable-default-apps"
      ]
    },
    "contextOptions": {
      "userAgent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36",
      "viewport": {
        "width": 1920,
        "height": 1080
      },
      "locale": "en-US",
      "timezoneId": "America/New_York"
    }
  }
}
EOF
}

clean_stale_profile_locks() {
  local pdir="$1"
  local lock="${pdir}/SingletonLock"
  if [ -L "$lock" ] || [ -e "$lock" ]; then
    local target
    target="$(readlink "$lock" 2>/dev/null || true)"
    local pid="${target##*-}"
    if [[ -z "$pid" || ! "$pid" =~ ^[0-9]+$ ]] || ! kill -0 "$pid" 2>/dev/null; then
      rm -f "${pdir}/SingletonLock" "${pdir}/SingletonCookie" "${pdir}/SingletonSocket" 2>/dev/null || true
    fi
  fi
}

VSIN_PRIMARY_PROFILE_DIR="${VSIN_PRIMARY_PROFILE_DIR:-${PROFILE_ROOT}/PickAlerts}"
VSIN_WORKER_PROFILE_DIR="${VSIN_WORKER_PROFILE_DIR:-${PROFILE_ROOT}/PickAlerts-VSiN2}"

write_mcp_config "${CFG_DIR}/mcp-8932-vsin-headed.json" "${VSIN_PRIMARY_PROFILE_DIR}" "false"
write_mcp_config "${CFG_DIR}/mcp-8935-vsin-worker.json" "${VSIN_WORKER_PROFILE_DIR}" "true"
write_mcp_config "${CFG_DIR}/mcp-8931-headless-1.json"  "${PROFILE_ROOT}/WallSt-Headless" "true"
write_mcp_config "${CFG_DIR}/mcp-8936-headless-2.json"  "${PROFILE_ROOT}/WallSt-Headless-2" "true"
write_mcp_config "${CFG_DIR}/mcp-8937-headless-3.json"  "${PROFILE_ROOT}/WallSt-Headless-3" "true"

cleanup() {
  echo "[$(date '+%Y-%m-%d %H:%M:%S')] Stopping Playwright MCP Studio cluster..."
  for spid in "${SUPERVISOR_PIDS[@]:-}"; do
    [ -n "$spid" ] && kill "$spid" 2>/dev/null || true
  done
  for p in "${PORTS[@]}"; do
    pkill -f "playwright-mcp.*--port ${p}" 2>/dev/null || true
  done
}
trap cleanup INT TERM EXIT

# Clear any previous listeners on our 5 ports before starting fresh supervisors
for p in "${PORTS[@]}"; do
  pkill -f "playwright-mcp.*--port ${p}" 2>/dev/null || true
done
rm -f /tmp/betsy_playwright_mcp_sessions.json 2>/dev/null || true
sleep 1

# Resolve installed playwright-mcp binary directly if cached in npx, avoiding concurrent npx registry races
PW_MCP_BIN=""
for cand in /Users/joe/.npm/_npx/*/node_modules/.bin/playwright-mcp; do
  if [ -x "$cand" ]; then
    PW_MCP_BIN="$cand"
    break
  fi
done

launch_supervised_mcp() {
  local port="$1"
  local label="$2"
  local cfg_path="$3"
  local profile_dir="$4"

  (
    trap 'exit 0' INT TERM
    while true; do
      pkill -f "playwright-mcp.*--port ${port}" 2>/dev/null || true
      clean_stale_profile_locks "$profile_dir"
      echo "[$(date '+%Y-%m-%d %H:%M:%S')] 🚀 Starting [${label}] on 127.0.0.1:${port} (Metal GPU, shared-browser-context)..."
      if [ -n "$PW_MCP_BIN" ] && [ -x "$PW_MCP_BIN" ]; then
        "$PW_MCP_BIN" \
          --config "$cfg_path" \
          --shared-browser-context \
          --init-script "$STEALTH_JS" \
          --host 127.0.0.1 \
          --port "$port"
      else
        npx --yes @playwright/mcp@latest \
          --config "$cfg_path" \
          --shared-browser-context \
          --init-script "$STEALTH_JS" \
          --host 127.0.0.1 \
          --port "$port"
      fi
      rc=$?
      echo "[$(date '+%Y-%m-%d %H:%M:%S')] ⚠️ [${label}] on port ${port} exited (rc=${rc}); restarting in 2s..."
      sleep 2
    done
  ) &
  SUPERVISOR_PIDS+=("$!")
}

launch_supervised_mcp 8932 "VSiN-Primary-Headed" "${CFG_DIR}/mcp-8932-vsin-headed.json" "${VSIN_PRIMARY_PROFILE_DIR}"
launch_supervised_mcp 8935 "VSiN-Worker-Headless" "${CFG_DIR}/mcp-8935-vsin-worker.json" "${VSIN_WORKER_PROFILE_DIR}"
launch_supervised_mcp 8931 "Headless-1-SICScore"  "${CFG_DIR}/mcp-8931-headless-1.json"  "${PROFILE_ROOT}/WallSt-Headless"
launch_supervised_mcp 8936 "Headless-2-RxForum"   "${CFG_DIR}/mcp-8936-headless-2.json"  "${PROFILE_ROOT}/WallSt-Headless-2"
launch_supervised_mcp 8937 "Headless-3-General"   "${CFG_DIR}/mcp-8937-headless-3.json"  "${PROFILE_ROOT}/WallSt-Headless-3"

wait
