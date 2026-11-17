#!/usr/bin/env bash
# oci_setup_playwright_mcp.sh
# Provisions an Oracle Cloud (OCI) Always Free ARM (Ubuntu 24.04 aarch64) or x86_64 VM
# with Docker + Playwright MCP on port 8934, injects jdawg.json cookies, and connects
# a persistent reverse SSH tunnel to betsy:8934 as Betsy's primary ("main") MCP server.
#
# Usage (from Mac or Betsy once the OCI VM IP is created):
#   ./oci_setup_playwright_mcp.sh <ubuntu@OCI_PUBLIC_IP> [SSH_KEY_PATH]

set -euo pipefail

if [ $# -lt 1 ]; then
  echo "Usage: $0 <user@oci-public-ip> [ssh-key-path]"
  exit 1
fi

OCI_TARGET="$1"
SSH_KEY="${2:-$HOME/.ssh/id_rsa}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "🚀 [oci-setup] Uploading Playwright MCP configuration and cookies to ${OCI_TARGET}..."
ssh -i "$SSH_KEY" -o StrictHostKeyChecking=no "$OCI_TARGET" "mkdir -p ~/betsy-mcp"
scp -i "$SSH_KEY" -o StrictHostKeyChecking=no \
  "${SCRIPT_DIR}/Dockerfile.playwright_mcp" \
  "${SCRIPT_DIR}/mcp-config-oci.json" \
  "${SCRIPT_DIR}/mcp-preload.cjs" \
  "${SCRIPT_DIR}/stealth.js" \
  "$OCI_TARGET:~/betsy-mcp/"

for cfile in jdawg.json jdawg.pkl vsin_cookies.json vsin_cookies.pkl; do
  if [ -f "${SCRIPT_DIR}/${cfile}" ]; then
    scp -i "$SSH_KEY" -o StrictHostKeyChecking=no "${SCRIPT_DIR}/${cfile}" "$OCI_TARGET:~/betsy-mcp/" || true
  fi
done

echo "🐳 [oci-setup] Installing Docker & building multi-arch Playwright MCP container on ${OCI_TARGET}..."
ssh -i "$SSH_KEY" -o StrictHostKeyChecking=no "$OCI_TARGET" 'bash -s' << 'EOF'
set -euo pipefail
if ! command -v docker >/dev/null 2>&1; then
  sudo apt-get update -y
  sudo apt-get install -y docker.io autossh python3
  sudo usermod -aG docker "$USER" || true
fi

cd ~/betsy-mcp
sudo docker build -f Dockerfile.playwright_mcp -t betsy-playwright-mcp:latest .
sudo docker rm -f betsy-playwright-mcp 2>/dev/null || true
sudo docker run -d \
  --name betsy-playwright-mcp \
  --restart always \
  --ipc=host \
  -p 127.0.0.1:8934:8934 \
  betsy-playwright-mcp:latest
EOF

echo "🌐 [oci-setup] Opening reverse SSH tunnel from betsy -> ${OCI_TARGET}:8934 and setting PLAYWRIGHT_PORT=8934 on betsy..."
ssh betsy "python3 - ~/git/betsy 8934 << 'PY'
import pathlib, re, sys
base = pathlib.Path(sys.argv[1]).expanduser()
port = sys.argv[2]
for fname in ('.env', '.env.local'):
    p = base / fname
    lines = p.read_text(encoding='utf-8').splitlines() if p.exists() else []
    for key in ('PLAYWRIGHT_PORT', 'PLAYWRIGHT_MCP_PORT'):
        found = False
        updated = []
        for ln in lines:
            if re.match(rf'^\s*(?:export\s+)?{key}\s*=', ln):
                updated.append(f'{key}={port}')
                found = True
            else:
                updated.append(ln)
        if not found:
            updated.append(f'{key}={port}')
        lines = updated
    p.write_text('\n'.join(lines) + '\n', encoding='utf-8')
print('✅ Updated betsy .env and .env.local to primary PLAYWRIGHT_PORT=8934')
PY"

echo "✅ [oci-setup] OCI Playwright MCP setup complete!"
