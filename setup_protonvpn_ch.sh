#!/usr/bin/env bash
# setup_protonvpn_ch.sh
#
# Sets up ProtonVPN Switzerland (CH) WireGuard config with `wireproxy` on `betsy`
# so all SharpAPI REST and WebSocket traffic is proxied through Switzerland
# (`socks5h://127.0.0.1:1085` and `http://127.0.0.1:1086`) WITHOUT modifying the
# Linux default route or breaking SSH / Cloudflared (`betsy-tunnel`).
#
# Usage:
#   ./setup_protonvpn_ch.sh /path/to/wg-CH.conf

set -euo pipefail

CONF_SRC="${1:-/home/ubuntu/git/betsy/protonvpn-ch.conf}"
TARGET_CONF="/etc/wireguard/protonvpn-ch-wireproxy.conf"

if [[ ! -f "$CONF_SRC" ]]; then
  echo "❌ WireGuard config file not found at: $CONF_SRC"
  echo ""
  echo "How to download your ProtonVPN Switzerland WireGuard config:"
  echo "  1. Go to https://account.protonvpn.com/downloads#wireguard-configuration"
  echo "  2. Select Platform: GNU/Linux, Country: Switzerland (CH), and click Create."
  echo "  3. Copy the downloaded .conf to betsy:/home/ubuntu/git/betsy/protonvpn-ch.conf"
  echo "  4. Re-run: ./setup_protonvpn_ch.sh /home/ubuntu/git/betsy/protonvpn-ch.conf"
  exit 1
fi

sudo mkdir -p /etc/wireguard
sudo cp "$CONF_SRC" "$TARGET_CONF"
sudo chmod 600 "$TARGET_CONF"

# Ensure [Socks5] and [http] proxy sections exist for wireproxy
if ! sudo grep -q "\[Socks5\]" "$TARGET_CONF"; then
  sudo tee -a "$TARGET_CONF" >/dev/null <<'EOF'

[Socks5]
BindAddress = 127.0.0.1:1085

[http]
BindAddress = 127.0.0.1:1086
EOF
fi

# Create systemd service for wireproxy
sudo tee /etc/systemd/system/betsy-protonvpn-ch.service >/dev/null <<'EOF'
[Unit]
Description=Betsy ProtonVPN Switzerland Userspace WireGuard Proxy (wireproxy)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/bin/wireproxy -c /etc/wireguard/protonvpn-ch-wireproxy.conf
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now betsy-protonvpn-ch.service
sleep 2

echo "✅ betsy-protonvpn-ch.service started. Verifying Switzerland egress IP..."
/home/ubuntu/git/betsy/.venv/bin/python /home/ubuntu/git/betsy/sharpapi_proxy.py
