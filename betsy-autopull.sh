#!/usr/bin/env bash
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-/home/ubuntu/git/betsy}"
BRANCH="master2"
CHECK_INTERVAL=15
DJANGO_UPGRADE_INTERVAL=21600
LAST_DJANGO_CHECK=0
VENV_PYTHON="${VENV_PYTHON:-$REPO_DIR/.venv/bin/python}"
VENV_PIP="${VENV_PIP:-$REPO_DIR/.venv/bin/pip}"

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:$PATH"
if [ -f "$HOME/.ssh/id_rsa" ]; then
    export GIT_SSH_COMMAND="ssh -o StrictHostKeyChecking=no -i $HOME/.ssh/id_rsa"
fi

check_django_stable_upgrade() {
    if [ -x "$VENV_PIP" ] && [ -x "$VENV_PYTHON" ]; then
        BEFORE_VER=$("$VENV_PYTHON" -c "import django; print(django.get_version())" 2>/dev/null || echo "")
        "$VENV_PIP" install --upgrade \
            "Django>=6.1.4" \
            "gunicorn>=27.0.1" \
            "whitenoise>=6.12.0" \
            "django-axes>=9.1.0" \
            "cryptography>=51.0.1" \
            "urllib3>=2.8.0" \
            "requests>=2.34.2" \
            --quiet 2>/dev/null || true
        AFTER_VER=$("$VENV_PYTHON" -c "import django; print(django.get_version())" 2>/dev/null || echo "")
        if [ -n "$BEFORE_VER" ] && [ -n "$AFTER_VER" ] && [ "$BEFORE_VER" != "$AFTER_VER" ]; then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] Auto-upgraded Django stable release: ${BEFORE_VER} -> ${AFTER_VER}. Restarting betsy-web.service..."
            sudo systemctl restart betsy-web || true
        fi
    fi
}

check_nightly_6am_upgrade() {
    EST_HOUR=$(TZ="America/New_York" date +%H 2>/dev/null || echo "")
    if [ "$EST_HOUR" = "06" ] && [ -x "$VENV_PYTHON" ] && [ -f "$REPO_DIR/nightly_system_upgrade.py" ]; then
        "$VENV_PYTHON" "$REPO_DIR/nightly_system_upgrade.py" --check-window || true
    fi
}

echo "[$(date '+%Y-%m-%d %H:%M:%S')] Starting Betsy Auto-Pull service for branch ${BRANCH} in ${REPO_DIR}..."

cd "$REPO_DIR" || exit 1

# Ensure git configuration ignores filemode differences on Linux
git config core.filemode false

while true; do
    NOW_TS=$(date +%s)
    if [ $((NOW_TS - LAST_DJANGO_CHECK)) -ge "$DJANGO_UPGRADE_INTERVAL" ]; then
        check_django_stable_upgrade
        LAST_DJANGO_CHECK=$NOW_TS
    fi

    # Daily 6:00 AM EST maintenance & OS upgrade check (shuts down Chrome & background apps, runs apt-get upgrade & do-release-upgrade, restarts services, alerts #betsy-knn on error)
    check_nightly_6am_upgrade

    if git fetch origin "$BRANCH" --quiet 2>/dev/null; then
        LOCAL=$(git rev-parse HEAD 2>/dev/null)
        REMOTE=$(git rev-parse "origin/$BRANCH" 2>/dev/null)

        if [ -n "$REMOTE" ] && [ -n "$LOCAL" ] && [ "$LOCAL" != "$REMOTE" ]; then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] New commit detected on origin/${BRANCH}: ${LOCAL:0:7} -> ${REMOTE:0:7}"

            # Check if requirements.txt or betsy-autopull.sh changed
            REQ_CHANGED=0
            AUTOPULL_CHANGED=0
            if git diff --name-only "$LOCAL" "$REMOTE" | grep -q '^requirements.txt$'; then
                REQ_CHANGED=1
            fi
            if git diff --name-only "$LOCAL" "$REMOTE" | grep -q '^betsy-autopull\.sh$'; then
                AUTOPULL_CHANGED=1
            fi

            # Fast-forward reset to match remote cleanly
            if git reset --hard "origin/$BRANCH"; then
                echo "[$(date '+%Y-%m-%d %H:%M:%S')] Working copy updated to $(git rev-parse --short HEAD)."

                if [ "$REQ_CHANGED" -eq 1 ] && [ -x "$VENV_PIP" ]; then
                    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Updating python dependencies from requirements.txt..."
                    "$VENV_PIP" install -r requirements.txt --quiet
                fi

                if [ "$AUTOPULL_CHANGED" -eq 1 ] && [ -f "$REPO_DIR/betsy-autopull.sh" ]; then
                    sudo cp "$REPO_DIR/betsy-autopull.sh" /usr/local/bin/betsy-autopull.sh 2>/dev/null || true
                    sudo chmod +x /usr/local/bin/betsy-autopull.sh 2>/dev/null || true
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
