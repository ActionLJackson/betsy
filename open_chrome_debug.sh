#!/bin/bash
# Close Google Chrome if it's already running to ensure port 9222 takes effect
echo "Closing existing Google Chrome instances..."
osascript -e 'quit app "Google Chrome"' 2>/dev/null
sleep 2

echo "Launching Google Chrome with remote debugging enabled on port 9222 using your default profile..."
/Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome --remote-debugging-port=9222 >/dev/null 2>&1 &
echo "Chrome launched. Please ensure you are logged into app.pikkit.com and mail.google.com in this browser window."
