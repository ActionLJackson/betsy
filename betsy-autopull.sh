#!/usr/bin/env bash
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-/home/ubuntu/git/betsy}"
if [ ! -d "$REPO_DIR/.git" ] && [ -d "$SCRIPT_DIR/.git" ]; then
    REPO_DIR="$SCRIPT_DIR"
fi
BRANCH="${BETSY_AUTOPULL_BRANCH:-master3}"
CHECK_INTERVAL=15
DJANGO_UPGRADE_INTERVAL=21600
LAST_DJANGO_CHECK=0
LAST_FETCH_ERR_LOG=0
VENV_PYTHON="${VENV_PYTHON:-$REPO_DIR/.venv/bin/python}"
VENV_PIP="${VENV_PIP:-$REPO_DIR/.venv/bin/pip}"

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:$PATH"
export GIT_TERMINAL_PROMPT=0

if [ -f "$HOME/.ssh/id_rsa" ]; then
    export GIT_SSH_COMMAND="ssh -o StrictHostKeyChecking=no -i $HOME/.ssh/id_rsa"
fi

load_azure_devops_pat() {
    if [ -n "${AZURE_DEVOPS_PAT:-}" ]; then
        printf '%s' "$AZURE_DEVOPS_PAT"
        return 0
    fi
    for env_f in "$REPO_DIR/.env.local" "$REPO_DIR/.env"; do
        if [ -f "$env_f" ]; then
            val=$(grep -E '^[[:space:]]*AZURE_DEVOPS_PAT=' "$env_f" | tail -n 1 | cut -d= -f2- | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//")
            if [ -n "$val" ]; then
                printf '%s' "$val"
                return 0
            fi
        fi
    done
    return 1
}

load_github_pat() {
    for var_name in GITHUB_PAT GITHUB_TOKEN GH_TOKEN; do
        val="${!var_name:-}"
        if [ -n "$val" ]; then
            printf '%s' "$val"
            return 0
        fi
    done
    for env_f in "$REPO_DIR/.env.local" "$REPO_DIR/.env"; do
        if [ -f "$env_f" ]; then
            val=$(grep -E '^[[:space:]]*(export[[:space:]]+)?(GITHUB_PAT|GITHUB_TOKEN|GH_TOKEN)=' "$env_f" | tail -n 1 | cut -d= -f2- | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//")
            if [ -n "$val" ]; then
                printf '%s' "$val"
                return 0
            fi
        fi
    done
    return 1
}

git_fetch_branch() {
    ORIGIN_URL=$(git remote get-url origin 2>/dev/null || echo "")
    if printf '%s' "$ORIGIN_URL" | grep -qiE 'dev\.azure\.com|visualstudio\.com'; then
        ADO_PAT=$(load_azure_devops_pat || true)
        if [ -n "$ADO_PAT" ]; then
            # Strip any embedded 'org@' username from Azure DevOps default clone URLs
            # (https://org@dev.azure.com/...) so git never prompts for a password for 'org'
            CLEAN_URL=$(printf '%s' "$ORIGIN_URL" | sed -E 's#^(https?://)[^/@]+@#\1#')
            B64_AUTH=$(printf ':%s' "$ADO_PAT" | base64 | tr -d '\r\n')
            unset ADO_PAT
            GIT_CONFIG_COUNT=1 \
            GIT_CONFIG_KEY_0="http.extraheader" \
            GIT_CONFIG_VALUE_0="AUTHORIZATION: Basic ${B64_AUTH}" \
            git fetch "$CLEAN_URL" "$BRANCH" --quiet
            rc=$?
            unset B64_AUTH
            return $rc
        fi
    elif printf '%s' "$ORIGIN_URL" | grep -qiE '^https://github\.com/'; then
        GH_PAT=$(load_github_pat || true)
        if [ -n "$GH_PAT" ]; then
            B64_AUTH=$(printf 'x-access-token:%s' "$GH_PAT" | base64 | tr -d '\r\n')
            unset GH_PAT
            GIT_CONFIG_COUNT=1 \
            GIT_CONFIG_KEY_0="http.https://github.com/.extraheader" \
            GIT_CONFIG_VALUE_0="AUTHORIZATION: Basic ${B64_AUTH}" \
            git fetch origin "$BRANCH" --quiet
            rc=$?
            unset B64_AUTH
            return $rc
        fi
    fi
    git fetch origin "$BRANCH" --quiet
}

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
    # Never trigger disruptive OS upgrades when run manually in an interactive SSH session
    if [ -t 0 ] || [ -n "${SSH_TTY:-}" ]; then
        return 0
    fi
    EST_HOUR=$(TZ="America/New_York" date +%H 2>/dev/null || echo "")
    if [ "$EST_HOUR" = "06" ] && [ -x "$VENV_PYTHON" ] && [ -f "$REPO_DIR/nightly_system_upgrade.py" ]; then
        "$VENV_PYTHON" "$REPO_DIR/nightly_system_upgrade.py" --check-window || true
    fi
}

cd "$REPO_DIR" || exit 1
SANITIZED_REMOTE=$(git remote get-url origin 2>/dev/null | sed -E 's#(https?://)[^/@]+@#\1***@#')
echo "[$(date '+%Y-%m-%d %H:%M:%S')] Starting Betsy Auto-Pull service for branch ${BRANCH} in ${REPO_DIR} (origin: ${SANITIZED_REMOTE:-unknown})..."

# Ensure git configuration ignores filemode differences on Linux
git config core.filemode false

while true; do
    NOW_TS=$(date +%s)

    # 1. Fetch & fast-forward branch FIRST before any scheduled maintenance checks
    FETCH_ERR=$(git_fetch_branch 2>&1)
    FETCH_RC=$?
    if [ "$FETCH_RC" -eq 0 ]; then
        # Ensure local tracking ref origin/$BRANCH is updated even on single-branch clones
        FETCH_HEAD_SHA=$(git rev-parse FETCH_HEAD 2>/dev/null || echo "")
        if [ -n "$FETCH_HEAD_SHA" ]; then
            git update-ref "refs/remotes/origin/$BRANCH" "$FETCH_HEAD_SHA" 2>/dev/null || true
        fi

        LOCAL=$(git rev-parse HEAD 2>/dev/null)
        REMOTE=$(git rev-parse "origin/$BRANCH" 2>/dev/null)

        if [ -n "$REMOTE" ] && [ -n "$LOCAL" ] && [ "$LOCAL" != "$REMOTE" ]; then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] New commit detected on origin/${BRANCH}: ${LOCAL:0:7} -> ${REMOTE:0:7}"

            REQ_CHANGED=0
            AUTOPULL_CHANGED=0
            LISTENER_UNIT_CHANGED=0
            LISTENER_CODE_CHANGED=0
            CHANGED_FILES=$(git diff --name-only "$LOCAL" "$REMOTE" || true)
            if printf '%s\n' "$CHANGED_FILES" | grep -q '^requirements\.txt$'; then
                REQ_CHANGED=1
            fi
            if printf '%s\n' "$CHANGED_FILES" | grep -q '^betsy-autopull\.sh$'; then
                AUTOPULL_CHANGED=1
            fi
            if printf '%s\n' "$CHANGED_FILES" | grep -q '^betsy-slack-listener\.service$'; then
                LISTENER_UNIT_CHANGED=1
            fi
            if printf '%s\n' "$CHANGED_FILES" | grep -qE '^(slack_listener\.py|watchdog_ai_agent\.py|betsy_watchdog\.py|watchdog_playbook\.md|betsy-slack-listener\.service)$'; then
                LISTENER_CODE_CHANGED=1
            fi

            if git reset --hard "origin/$BRANCH"; then
                chmod 600 "$REPO_DIR/.env" "$REPO_DIR/.env.local" "$REPO_DIR/env.txt" 2>/dev/null || true
                echo "[$(date '+%Y-%m-%d %H:%M:%S')] Working copy updated to $(git rev-parse --short HEAD)."

                if [ "$REQ_CHANGED" -eq 1 ] && [ -x "$VENV_PIP" ]; then
                    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Updating python dependencies from requirements.txt..."
                    "$VENV_PIP" install --upgrade -r requirements.txt --quiet
                fi

                if [ "$AUTOPULL_CHANGED" -eq 1 ] && [ -f "$REPO_DIR/betsy-autopull.sh" ]; then
                    sudo cp "$REPO_DIR/betsy-autopull.sh" /usr/local/bin/betsy-autopull.sh 2>/dev/null || true
                    sudo chmod +x /usr/local/bin/betsy-autopull.sh 2>/dev/null || true
                fi

                if [ "$LISTENER_UNIT_CHANGED" -eq 1 ] && [ -f "$REPO_DIR/betsy-slack-listener.service" ]; then
                    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Syncing betsy-slack-listener.service..."
                    sudo cp "$REPO_DIR/betsy-slack-listener.service" /etc/systemd/system/betsy-slack-listener.service 2>/dev/null || true
                    sudo systemctl daemon-reload 2>/dev/null || true
                fi

                if [ "$LISTENER_CODE_CHANGED" -eq 1 ] && [ -f "/etc/systemd/system/betsy-slack-listener.service" ]; then
                    if systemctl is-enabled betsy-slack-listener >/dev/null 2>&1 || systemctl is-active betsy-slack-listener >/dev/null 2>&1 || [ "$LISTENER_UNIT_CHANGED" -eq 1 ]; then
                        echo "[$(date '+%Y-%m-%d %H:%M:%S')] Enabling/restarting betsy-slack-listener.service..."
                        sudo systemctl enable --now betsy-slack-listener 2>/dev/null || true
                        if sudo systemctl restart betsy-slack-listener 2>/dev/null; then
                            echo "[$(date '+%Y-%m-%d %H:%M:%S')] betsy-slack-listener.service successfully restarted."
                        else
                            echo "[$(date '+%Y-%m-%d %H:%M:%S')] Warning: Failed to restart betsy-slack-listener.service."
                        fi
                    fi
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
    else
        if [ $((NOW_TS - LAST_FETCH_ERR_LOG)) -ge 300 ]; then
            CLEAN_ERR=$(printf '%s' "$FETCH_ERR" | sed -E 's#(https?://)[^/@]+@#\1***@#g' | tr '\n' ' ')
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] Warning: git fetch origin ${BRANCH} failed (rc=${FETCH_RC}): ${CLEAN_ERR}"
            LAST_FETCH_ERR_LOG=$NOW_TS
        fi
    fi

    if [ $((NOW_TS - LAST_DJANGO_CHECK)) -ge "$DJANGO_UPGRADE_INTERVAL" ]; then
        check_django_stable_upgrade
        LAST_DJANGO_CHECK=$NOW_TS
    fi

    # Daily 6:00 AM EST maintenance & OS upgrade check (only runs under non-interactive systemd daemon)
    check_nightly_6am_upgrade

    sleep "$CHECK_INTERVAL"
done
