#!/usr/bin/env bash
# modal_betsy/push_to_modal_git.sh
# Pushes your local branch (default: master3) directly to your private Modal Git server
# (`/vol/git/betsy.git` on Modal Volume `betsy-git-repos`) over Modal's authenticated CLI.
# Works with ZERO public internet endpoints — even when Tailscale isn't running!

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BRANCH="${1:-master3}"
PROFILE="${MODAL_PROFILE:-joeyi711}"
MODAL_BIN="${REPO_DIR}/.venv/bin/modal"

if [ ! -x "$MODAL_BIN" ]; then
  MODAL_BIN="$(command -v modal)"
fi

cd "$REPO_DIR"
echo "📦 Pushing local branch '${BRANCH}' to private Modal Git server (profile=${PROFILE})..."
exec env MODAL_PROFILE="$PROFILE" "$MODAL_BIN" run modal_betsy/app.py --job git_push --branch "$BRANCH"
