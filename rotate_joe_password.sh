#!/usr/bin/env bash
# rotate_joe_password.sh
#
# 1. Upgrades Django (>=6.1.4) and web/TLS security packages (gunicorn, whitenoise,
#    django-axes, cryptography, urllib3, requests) to the latest patched versions
#    on both local (.venv) and Lightsail (betsy).
# 2. Rotates admin user 'joe' (or --username <user>) to a fresh 36-character
#    (~225-bit entropy) password, revokes old sessions, clears active lockouts,
#    and synchronizes the exact same password across Mac Studio and Lightsail (betsy)
#    via stdin (never exposing secrets in CLI argv / ps output or log files).
#
# Usage:
#   ./rotate_joe_password.sh
#   ./rotate_joe_password.sh --local-only
#   ./rotate_joe_password.sh --skip-upgrade
#   ./rotate_joe_password.sh --username joe --length 40

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_USER="joe"
PW_LENGTH=36
LOCAL_ONLY=0
SKIP_UPGRADE=0
REMOTE_HOST="betsy"
REMOTE_DIR="/home/ubuntu/git/betsy"
REMOTE_PYTHON="${REMOTE_DIR}/.venv/bin/python"
REMOTE_PIP="${REMOTE_DIR}/.venv/bin/pip"
REMOTE_MANAGE="${REMOTE_DIR}/django/manage.py"

SECURITY_PKGS=(
  "Django>=6.1.4"
  "gunicorn>=27.0.1"
  "whitenoise>=6.12.0"
  "django-axes>=9.1.0"
  "cryptography>=51.0.1"
  "urllib3>=2.8.0"
  "requests>=2.34.2"
)

while [[ $# -gt 0 ]]; do
  case "$1" in
    --username)
      TARGET_USER="${2:-joe}"
      shift 2
      ;;
    --length)
      PW_LENGTH="${2:-36}"
      shift 2
      ;;
    --local-only)
      LOCAL_ONLY=1
      shift
      ;;
    --skip-upgrade)
      SKIP_UPGRADE=1
      shift
      ;;
    --remote-host)
      REMOTE_HOST="${2:-betsy}"
      shift 2
      ;;
    *)
      echo "Unknown option: $1" >&2
      echo "Usage: $0 [--username joe] [--length 36] [--local-only] [--skip-upgrade] [--remote-host betsy]" >&2
      exit 1
      ;;
  esac
done

if [[ -x "${SCRIPT_DIR}/.venv/bin/python" ]]; then
  LOCAL_PYTHON="${SCRIPT_DIR}/.venv/bin/python"
  LOCAL_PIP="${SCRIPT_DIR}/.venv/bin/pip"
elif [[ -x "/home/ubuntu/git/betsy/.venv/bin/python" ]]; then
  LOCAL_PYTHON="/home/ubuntu/git/betsy/.venv/bin/python"
  LOCAL_PIP="/home/ubuntu/git/betsy/.venv/bin/pip"
else
  LOCAL_PYTHON="python3"
  LOCAL_PIP="pip3"
fi

if [[ "$SKIP_UPGRADE" -eq 0 ]]; then
  echo "⬆️ Upgrading local Django & security-critical web packages to latest patched releases..."
  "$LOCAL_PIP" install --upgrade "${SECURITY_PKGS[@]}" --quiet
  LOCAL_DJ_VER="$("$LOCAL_PYTHON" -c "import django; print(django.get_version())")"
  echo "✅ Local Django upgraded to v${LOCAL_DJ_VER}."
fi

# Generate high-entropy password in memory via Python secrets.SystemRandom
NEW_PW="$("$LOCAL_PYTHON" - "$PW_LENGTH" << 'PY'
import secrets
import sys

length = max(24, int(sys.argv[1]))
upper = "ABCDEFGHJKLMNPQRSTUVWXYZ"
lower = "abcdefghijkmnopqrstuvwxyz"
digits = "23456789"
symbols = "!@#%^&*-_=+[]{}:,.?"
alphabet = upper + lower + digits + symbols
rng = secrets.SystemRandom()
chars = [
    *(secrets.choice(upper) for _ in range(4)),
    *(secrets.choice(lower) for _ in range(4)),
    *(secrets.choice(digits) for _ in range(4)),
    *(secrets.choice(symbols) for _ in range(4)),
]
chars.extend(secrets.choice(alphabet) for _ in range(length - len(chars)))
rng.shuffle(chars)
sys.stdout.write("".join(chars))
PY
)"

echo "🔐 Rotating password for '${TARGET_USER}' on local database (${SCRIPT_DIR}/django)..."
printf '%s' "$NEW_PW" | "$LOCAL_PYTHON" "${SCRIPT_DIR}/django/manage.py" rotate_admin_password \
  --username "$TARGET_USER" \
  --stdin \
  --create-if-missing \
  --quiet-secret

CURRENT_USER="$(id -un 2>/dev/null || echo "")"
if [[ "$LOCAL_ONLY" -eq 0 && "$CURRENT_USER" != "ubuntu" ]]; then
  if [[ "$SKIP_UPGRADE" -eq 0 ]]; then
    echo "⬆️ Upgrading Django & security packages on Lightsail (${REMOTE_HOST})..."
    ssh -o ConnectTimeout=10 "$REMOTE_HOST" \
      "${REMOTE_PIP} install --upgrade 'Django>=6.1.4' 'gunicorn>=27.0.1' 'whitenoise>=6.12.0' 'django-axes>=9.1.0' 'cryptography>=51.0.1' 'urllib3>=2.8.0' 'requests>=2.34.2' --quiet && ${REMOTE_PYTHON} -c 'import django; print(\"   Lightsail Django: v\" + django.get_version())'" || \
      echo "⚠️ Warning: Could not upgrade packages on Lightsail over SSH." >&2
  fi

  echo "🌐 Syncing '${TARGET_USER}' password & restarting betsy-web on Lightsail (${REMOTE_HOST})..."
  if printf '%s' "$NEW_PW" | ssh -o ConnectTimeout=10 "$REMOTE_HOST" \
    "${REMOTE_PYTHON} ${REMOTE_MANAGE} rotate_admin_password --username ${TARGET_USER} --stdin --create-if-missing --quiet-secret && sudo systemctl restart betsy-web"; then
    echo "✅ Synced '${TARGET_USER}' password, cleared sessions/lockouts, and restarted betsy-web on Lightsail (${REMOTE_HOST})."
  else
    echo "⚠️ Warning: Could not reach Lightsail (${REMOTE_HOST}) over SSH. Local DB was updated; re-run when SSH is reachable." >&2
  fi
elif [[ "$CURRENT_USER" == "ubuntu" ]]; then
  sudo systemctl restart betsy-web 2>/dev/null || true
fi

echo ""
echo "=================================================================="
echo "✅ High-entropy password set for admin '${TARGET_USER}' (save in password manager):"
printf '   %s\n' "$NEW_PW"
echo "=================================================================="
unset NEW_PW
