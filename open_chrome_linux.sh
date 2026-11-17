#!/bin/bash
# open_chrome_linux.sh
# Launches Betsy's local Playwright MCP server on port 8933 with /usr/bin/google-chrome-stable,
# WallSt profile (/tmp/chrome-profile), stealth.js, and jdawg.json cookies.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
bash "${SCRIPT_DIR}/playwright_linux.sh" --daemon "$@"
