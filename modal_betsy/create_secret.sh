#!/usr/bin/env bash
# modal_betsy/create_secret.sh
# Creates/updates the `betsy-secrets` Modal Secret from a local, git-ignored `.env.modal` file.
# NEVER commit `.env.modal` to git!

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${1:-${REPO_DIR}/.env.modal}"
SECRET_NAME="${MODAL_BETSY_SECRET_NAME:-betsy-secrets}"

if [ ! -f "$ENV_FILE" ]; then
  cat << 'EOF'
❌ Missing .env.modal file.
Create a git-ignored `.env.modal` in the repo root with freshly rotated credentials:

  # Fresh TLS PostgreSQL (NOT the compromised Azure VM)
  SPORTS_DB_DSN="postgresql://postgres:<NEW_STRONG_PW>@<CLEAN_DB_HOST>:5432/sports?sslmode=require"
  DATABASE_URL="postgresql://postgres:<NEW_STRONG_PW>@<CLEAN_DB_HOST>:5432/sports?sslmode=require"

  # Fresh Django secret key (auto-generated below if omitted)
  DJANGO_SECRET_KEY="<64-char-random-secret>"
  DJANGO_DEBUG="0"
  BETSY_ENV="production"

  # Rotated API / Slack / Pikkit tokens
  SLACK_BOT_TOKEN="xoxb-..."
  OPENAI_API_KEY="sk-..."
  GEMINI_API_KEY="AIza..."
  ANTHROPIC_API_KEY="sk-ant-..."
  PIKKIT_AUTH_TOKEN="..."

Then re-run:
  bash modal_betsy/create_secret.sh .env.modal
EOF
  exit 1
fi

chmod 600 "$ENV_FILE" || true

# Build args array safely without echoing secrets to stdout
ARGS=()
HAS_DJANGO_SECRET=0
while IFS= read -r line || [ -n "$line" ]; do
  line="${line#"${line%%[![:space:]]*}"}"
  [ -z "$line" ] && continue
  [[ "$line" == \#* ]] && continue
  [[ "$line" != *=* ]] && continue
  key="${line%%=*}"
  val="${line#*=}"
  key="${key%"${key##*[![:space:]]}"}"
  # Strip optional matching single/double quotes around value
  if [[ "$val" =~ ^\"(.*)\"$ ]]; then
    val="${BASH_REMATCH[1]}"
  elif [[ "$val" =~ ^\'(.*)\'$ ]]; then
    val="${BASH_REMATCH[1]}"
  fi
  if [ "$key" = "DJANGO_SECRET_KEY" ] && [ -n "$val" ]; then
    HAS_DJANGO_SECRET=1
  fi
  ARGS+=("${key}=${val}")
done < "$ENV_FILE"

if [ "$HAS_DJANGO_SECRET" -eq 0 ]; then
  GEN_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(50))')"
  ARGS+=("DJANGO_SECRET_KEY=${GEN_KEY}")
  echo "🔐 Generated a fresh 50-byte DJANGO_SECRET_KEY."
fi

MODAL_BIN="${REPO_DIR}/.venv/bin/modal"
if [ ! -x "$MODAL_BIN" ]; then
  MODAL_BIN="$(command -v modal)"
fi
PROFILE="${MODAL_PROFILE:-joeyi711}"

echo "🚀 Uploading ${#ARGS[@]} keys to Modal secret '${SECRET_NAME}' (profile=${PROFILE}, HTTPS via ~/.modal.toml — no SSH/IP)..."
MODAL_PROFILE="${PROFILE}" "${MODAL_BIN}" secret create --force "${SECRET_NAME}" "${ARGS[@]}"
echo "✅ Modal secret '${SECRET_NAME}' is ready."
