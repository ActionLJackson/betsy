#!/bin/bash
set -e

# Support both 'google-chrome-stable' and 'google-chrome'
CHROME_BIN=""
if command -v google-chrome-stable &> /dev/null; then
    CHROME_BIN="google-chrome-stable"
elif command -v google-chrome &> /dev/null; then
    CHROME_BIN="google-chrome"
elif command -v chromium &> /dev/null; then
    CHROME_BIN="chromium"
elif command -v chromium-browser &> /dev/null; then
    CHROME_BIN="chromium-browser"
else
    echo "Error: Neither google-chrome nor chromium found in PATH"
    exit 1
fi

echo "Starting $CHROME_BIN in headless remote-debugging mode on port 9222..."
mkdir -p /tmp/chrome-profile

$CHROME_BIN \
  --headless=new \
  --no-sandbox \
  --disable-gpu \
  --disable-dev-shm-usage \
  --remote-debugging-port=9222 \
  --user-data-dir=/tmp/chrome-profile > /tmp/chrome-debug.log 2>&1 &

CHROME_PID=$!
echo "Chrome launched with PID $CHROME_PID. Waiting for port 9222..."

for i in {1..30}; do
  if curl -s http://127.0.0.1:9222/json/version > /dev/null 2>&1; then
    echo "Google Chrome remote debugging is active and listening on port 9222!"
    exit 0
  fi
  sleep 1
done

echo "Error: Chrome failed to open port 9222 within 30 seconds. Log output:"
cat /tmp/chrome-debug.log
exit 1
