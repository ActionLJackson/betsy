#!/usr/bin/env bash
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-$SCRIPT_DIR}"
BRANCH="master2"
CHECK_INTERVAL=15
VENV_PYTHON="${VENV_PYTHON:-$REPO_DIR/.venv/bin/python}"
VENV_PIP="${VENV_PIP:-$REPO_DIR/.venv/bin/pip}"

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:$PATH"
if [ -f "$HOME/.ssh/id_rsa" ]; then
    export GIT_SSH_COMMAND="ssh -o StrictHostKeyChecking=no -i $HOME/.ssh/id_rsa"
fi

echo "[$(date '+%Y-%m-%d %H:%M:%S')] Starting Betsy Auto-Pull service for branch ${BRANCH} in ${REPO_DIR}..."

cd "$REPO_DIR" || exit 1

# Ensure git configuration ignores filemode differences on Linux
git config core.filemode false

while true; do
    if git fetch origin "$BRANCH" --quiet 2>/dev/null; then
        LOCAL=$(git rev-parse HEAD 2>/dev/null)
        REMOTE=$(git rev-parse "origin/$BRANCH" 2>/dev/null)

        if [ -n "$REMOTE" ] && [ -n "$LOCAL" ] && [ "$LOCAL" != "$REMOTE" ]; then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] New commit detected on origin/${BRANCH}: ${LOCAL:0:7} -> ${REMOTE:0:7}"

            # Check if requirements.txt changed
            REQ_CHANGED=0
            if git diff --name-only "$LOCAL" "$REMOTE" | grep -q '^requirements.txt$'; then
                REQ_CHANGED=1
            fi

            # Fast-forward reset to match remote cleanly
            if git reset --hard "origin/$BRANCH"; then
                echo "[$(date '+%Y-%m-%d %H:%M:%S')] Working copy updated to $(git rev-parse --short HEAD)."

                if [ "$REQ_CHANGED" -eq 1 ] && [ -x "$VENV_PIP" ]; then
                    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Updating python dependencies from requirements.txt..."
                    "$VENV_PIP" install -r requirements.txt --quiet
                fi

                echo "[$(date '+%Y-%m-%d %H:%M:%S')] Restarting betsy-web.service..."
                if sudo systemctl restart betsy-web; then
                    echo "[$(date '+%Y-%m-%d %H:%M:%S')] betsy-web.service successfully restarted."
                else
                    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Warning: Failed to restart betsy-web.service."
                fi
            else
                echo "[$(date '+%Y-%m-%d %H:%M:%S')] Error: git reset --hard origin/${BRANCH} failed."
            fi
        fi
    fi
    sleep "$CHECK_INTERVAL"
done
