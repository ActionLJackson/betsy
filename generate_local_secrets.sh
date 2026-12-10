#!/usr/bin/env bash
# generate_local_secrets.sh
# Generates self-mintable local secrets (DJANGO_SECRET_KEY) directly into .env on this host,
# locks .env permissions to 0600, and reports which external credentials are present vs. missing
# (NEVER prints secret values).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-$SCRIPT_DIR}"
ENV_FILE="${REPO_DIR}/.env"

PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="python3"
fi

touch "$ENV_FILE"
chmod 600 "$ENV_FILE"
if [ -f "${REPO_DIR}/.env.local" ]; then
  chmod 600 "${REPO_DIR}/.env.local"
fi

has_nonempty_key() {
  local key="$1"
  for f in "${REPO_DIR}/.env" "${REPO_DIR}/.env.local"; do
    if [ -f "$f" ] && grep -Eq "^[[:space:]]*(export[[:space:]]+)?${key}=[[:space:]]*[^[:space:]#]" "$f"; then
      return 0
    fi
  done
  return 1
}

if has_nonempty_key "DJANGO_SECRET_KEY"; then
  echo "✅ DJANGO_SECRET_KEY is already set."
else
  NEW_KEY="$("$PYTHON_BIN" -c 'import secrets; print(secrets.token_urlsafe(50))')"
  printf '\nDJANGO_SECRET_KEY=%s\n' "$NEW_KEY" >> "$ENV_FILE"
  unset NEW_KEY
  chmod 600 "$ENV_FILE"
  echo "✅ Generated new DJANGO_SECRET_KEY in ${ENV_FILE} (mode 600)."
fi

echo ""
echo "🔍 Checking credential presence via betsy_watchdog.py (values are never printed):"
"$PYTHON_BIN" -c "
import json, sys
sys.path.insert(0, '${REPO_DIR}')
import betsy_watchdog as w
print(json.dumps(w.get_credentials_and_env_health(), indent=2))
"

echo ""
echo "🔍 Git remote:"
git -C "$REPO_DIR" remote -v | sed -E 's#(https?://)[^/@]+@#\1***@#g'
