#!/usr/bin/env bash
# betsy-autopull.sh
# =================
# Hardened Git auto-pull service for Betsy:
#   1. SSH-only direct to GitHub (`git@github.com:ActionLJackson/betsy.git`) using a dedicated
#      read-only Deploy Key + pinned known_hosts (PAT fetching disabled by default).
#   2. Strict cryptographic commit-signature verification (GPG and/or Git SSH signing) against
#      root-owned trust anchors OUTSIDE the repo (`/etc/betsy/`) BEFORE applying any commit.
#   3. Strict fast-forward only (`git merge-base --is-ancestor` + `git merge --ff-only`) —
#      blocks force-pushes and history rewrites on `master3`.
#   4. Zero root self-modification: never `sudo cp` scripts or systemd unit files from git.
#
# Environment configuration (typically set in /etc/betsy/autopull.env, owned by root:root 0644):
#   BETSY_AUTOPULL_BRANCH       Branch to track (default: master3)
#   BETSY_REQUIRE_SIGNED_COMMIT 1 (default) = refuse any commit lacking a trusted GPG/SSH signature
#   BETSY_SIG_MODE              auto (default) | gpg | ssh
#   BETSY_GPG_KEYRING           Path to root-owned GPG keyring (default: /etc/betsy/trusted_signers.gpg)
#   BETSY_TRUSTED_FINGERPRINTS  Path to newline-separated allowed GPG primary fingerprints
#                               (default: /etc/betsy/trusted_fingerprints.txt)
#   BETSY_SSH_ALLOWED_SIGNERS   Path to root-owned git ssh allowed_signers file
#                               (default: /etc/betsy/allowed_signers)
#   BETSY_DEPLOY_SSH_KEY        Path to read-only GitHub deploy key
#                               (default: ~/.ssh/betsy_deploy_ro, fallback ~/.ssh/id_ed25519)
#   BETSY_SSH_KNOWN_HOSTS       Pinned known_hosts path (default: ~/.ssh/known_hosts)
#   BETSY_ALLOW_PAT_FETCH       0 (default, SSH-only) | 1 (legacy HTTPS PAT fallback)
#   BETSY_AUTOPULL_ONCE         1 = run a single fetch/verify/update pass and exit (for tests/cron)

set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-/home/ubuntu/git/betsy}"
if [ ! -d "$REPO_DIR/.git" ] && [ -d "$SCRIPT_DIR/.git" ]; then
    REPO_DIR="$SCRIPT_DIR"
fi

# Load root-owned immutable autopull policy if present (never from git repo!)
if [ -f "/etc/betsy/autopull.env" ]; then
    # shellcheck disable=SC1091
    source "/etc/betsy/autopull.env"
fi

BRANCH="${BETSY_AUTOPULL_BRANCH:-master3}"
CHECK_INTERVAL="${BETSY_AUTOPULL_INTERVAL:-15}"
DJANGO_UPGRADE_INTERVAL="${BETSY_DJANGO_UPGRADE_INTERVAL:-21600}"
LAST_DJANGO_CHECK=0
LAST_FETCH_ERR_LOG=0
LAST_SEC_ALERT_SHA=""
VENV_PYTHON="${VENV_PYTHON:-$REPO_DIR/.venv/bin/python}"
VENV_PIP="${VENV_PIP:-$REPO_DIR/.venv/bin/pip}"

REQUIRE_SIGNED="${BETSY_REQUIRE_SIGNED_COMMIT:-1}"
SIG_MODE="${BETSY_SIG_MODE:-auto}"
GPG_KEYRING="${BETSY_GPG_KEYRING:-/etc/betsy/trusted_signers.gpg}"
TRUSTED_FPR_FILE="${BETSY_TRUSTED_FINGERPRINTS:-/etc/betsy/trusted_fingerprints.txt}"
SSH_ALLOWED_SIGNERS="${BETSY_SSH_ALLOWED_SIGNERS:-/etc/betsy/allowed_signers}"
ALLOW_PAT_FETCH="${BETSY_ALLOW_PAT_FETCH:-0}"
ALLOWED_REMOTE_REGEX="${BETSY_ALLOWED_REMOTE_REGEX:-^git@github\.com:ActionLJackson/betsy(\.git)?$}"
RUN_ONCE="${BETSY_AUTOPULL_ONCE:-0}"

export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:$PATH"
export GIT_TERMINAL_PROMPT=0

configure_ssh_transport() {
    local key_path="${BETSY_DEPLOY_SSH_KEY:-}"
    if [ -z "$key_path" ]; then
        for cand in "$HOME/.ssh/betsy_deploy_ro" "$HOME/.ssh/id_ed25519" "$HOME/.ssh/id_rsa"; do
            if [ -f "$cand" ]; then
                key_path="$cand"
                break
            fi
        done
    fi
    local known_hosts="${BETSY_SSH_KNOWN_HOSTS:-$HOME/.ssh/known_hosts}"
    if [ -n "$key_path" ] && [ -f "$key_path" ]; then
        if [ -f "$known_hosts" ]; then
            export GIT_SSH_COMMAND="ssh -i ${key_path} -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=${known_hosts} -o BatchMode=yes"
        else
            export GIT_SSH_COMMAND="ssh -i ${key_path} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -o BatchMode=yes"
        fi
    fi
}

log_msg() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"
}

security_reject() {
    local commit_sha="$1"
    local reason="$2"
    if [ "$LAST_SEC_ALERT_SHA" != "${commit_sha}:${reason}" ]; then
        log_msg "🚨 [SECURITY-BLOCK] Refusing origin/${BRANCH} (${commit_sha:0:12}): ${reason}"
        LAST_SEC_ALERT_SHA="${commit_sha}:${reason}"
    fi
}

load_github_pat() {
    for var_name in GITHUB_PAT GITHUB_TOKEN GH_TOKEN; do
        local val="${!var_name:-}"
        if [ -n "$val" ]; then
            printf '%s' "$val"
            return 0
        fi
    done
    return 1
}

git_fetch_branch() {
    local origin_url
    origin_url=$(git remote get-url origin 2>/dev/null || echo "")

    if [ "$ALLOW_PAT_FETCH" != "1" ]; then
        # Strictly reject HTTPS/PAT remotes and non-GitHub origins (e.g. dev.azure.com)
        if ! printf '%s' "$origin_url" | grep -qE "$ALLOWED_REMOTE_REGEX"; then
            echo "Blocked untrusted or non-SSH origin URL '${origin_url}'. Expected SSH match for ${ALLOWED_REMOTE_REGEX} (set BETSY_ALLOW_PAT_FETCH=1 only for temporary migration)." >&2
            return 78
        fi
        git fetch --no-tags origin "$BRANCH" --quiet
        return $?
    fi

    # Legacy opt-in PAT fallback (GitHub HTTPS only; Azure DevOps PAT fetch intentionally removed)
    if printf '%s' "$origin_url" | grep -qiE '^https://github\.com/'; then
        local gh_pat
        gh_pat=$(load_github_pat || true)
        if [ -n "$gh_pat" ]; then
            local b64_auth rc
            b64_auth=$(printf 'x-access-token:%s' "$gh_pat" | base64 | tr -d '\r\n')
            unset gh_pat
            GIT_CONFIG_COUNT=1 \
            GIT_CONFIG_KEY_0="http.https://github.com/.extraheader" \
            GIT_CONFIG_VALUE_0="AUTHORIZATION: Basic ${b64_auth}" \
            git fetch --no-tags origin "$BRANCH" --quiet
            rc=$?
            unset b64_auth
            return $rc
        fi
    fi
    git fetch --no-tags origin "$BRANCH" --quiet
}

verify_commit_gpg() {
    local commit_sha="$1"
    if [ ! -f "$GPG_KEYRING" ]; then
        return 1
    fi
    local tmp_gnupg
    tmp_gnupg="$(mktemp -d /tmp/betsy-gpg-verify.XXXXXX)"
    chmod 700 "$tmp_gnupg"

    local raw_out rc=1
    if gpg --homedir "$tmp_gnupg" --batch --quiet --import "$GPG_KEYRING" >/dev/null 2>&1; then
        raw_out=$(GNUPGHOME="$tmp_gnupg" git verify-commit --raw "$commit_sha" 2>&1)
        rc=$?
    else
        raw_out="Failed to import trusted GPG keyring: $GPG_KEYRING"
        rc=1
    fi
    rm -rf "$tmp_gnupg"

    if [ "$rc" -ne 0 ]; then
        return 1
    fi

    # Require VALIDSIG and optionally enforce exact primary key fingerprint allowlist
    local valid_line sig_fpr primary_fpr
    valid_line=$(printf '%s\n' "$raw_out" | grep '^\[GNUPG:\] VALIDSIG ' | head -n 1 || true)
    if [ -z "$valid_line" ]; then
        return 1
    fi
    # VALIDSIG format: [GNUPG:] VALIDSIG <sig_fpr> <date> <ts> ... <primary_fpr>
    sig_fpr=$(printf '%s' "$valid_line" | awk '{print toupper($3)}')
    primary_fpr=$(printf '%s' "$valid_line" | awk '{print toupper($NF)}')

    if [ -f "$TRUSTED_FPR_FILE" ]; then
        local matched=0 allowed_fpr
        while IFS= read -r allowed_fpr || [ -n "$allowed_fpr" ]; do
            allowed_fpr=$(printf '%s' "$allowed_fpr" | sed -E 's/#.*$//' | tr -d '[:space:]' | tr '[:lower:]' '[:upper:]')
            [ -z "$allowed_fpr" ] && continue
            if [ "$allowed_fpr" = "$sig_fpr" ] || [ "$allowed_fpr" = "$primary_fpr" ]; then
                matched=1
                break
            fi
        done < "$TRUSTED_FPR_FILE"
        if [ "$matched" -ne 1 ]; then
            return 2
        fi
    fi
    return 0
}

verify_commit_ssh() {
    local commit_sha="$1"
    if [ ! -f "$SSH_ALLOWED_SIGNERS" ]; then
        return 1
    fi
    git -c gpg.format=ssh \
        -c "gpg.ssh.allowedSignersFile=${SSH_ALLOWED_SIGNERS}" \
        verify-commit "$commit_sha" >/dev/null 2>&1
    return $?
}

verify_trusted_commit() {
    local commit_sha="$1"
    if [ "$REQUIRE_SIGNED" != "1" ]; then
        return 0
    fi

    # Detect signature header type from raw commit object
    local commit_obj has_gpg=0 has_ssh=0
    commit_obj=$(git cat-file commit "$commit_sha" 2>/dev/null || echo "")
    if printf '%s\n' "$commit_obj" | grep -q 'BEGIN PGP SIGNATURE'; then
        has_gpg=1
    fi
    if printf '%s\n' "$commit_obj" | grep -q 'BEGIN SSH SIGNATURE'; then
        has_ssh=1
    fi

    if [ "$has_gpg" -eq 0 ] && [ "$has_ssh" -eq 0 ]; then
        security_reject "$commit_sha" "Commit is UNSIGNED (strict signature enforcement active)"
        return 1
    fi

    case "$SIG_MODE" in
        gpg)
            if [ "$has_gpg" -ne 1 ]; then
                security_reject "$commit_sha" "Expected GPG signature (BETSY_SIG_MODE=gpg)"
                return 1
            fi
            if verify_commit_gpg "$commit_sha"; then
                return 0
            fi
            security_reject "$commit_sha" "GPG signature failed verification against ${GPG_KEYRING} / ${TRUSTED_FPR_FILE}"
            return 1
            ;;
        ssh)
            if [ "$has_ssh" -ne 1 ]; then
                security_reject "$commit_sha" "Expected SSH signature (BETSY_SIG_MODE=ssh)"
                return 1
            fi
            if verify_commit_ssh "$commit_sha"; then
                return 0
            fi
            security_reject "$commit_sha" "SSH signature failed verification against ${SSH_ALLOWED_SIGNERS}"
            return 1
            ;;
        auto|*)
            if [ "$has_gpg" -eq 1 ] && verify_commit_gpg "$commit_sha"; then
                return 0
            fi
            if [ "$has_ssh" -eq 1 ] && verify_commit_ssh "$commit_sha"; then
                return 0
            fi
            security_reject "$commit_sha" "Signature NOT trusted by configured GPG keyring (${GPG_KEYRING}) or SSH allowed_signers (${SSH_ALLOWED_SIGNERS})"
            return 1
            ;;
    esac
}

verify_fast_forward_only() {
    local local_sha="$1"
    local remote_sha="$2"
    if ! git merge-base --is-ancestor "$local_sha" "$remote_sha" 2>/dev/null; then
        security_reject "$remote_sha" "Non-fast-forward history rewrite / force-push detected (${local_sha:0:7} is NOT an ancestor of ${remote_sha:0:7})"
        return 1
    fi
    return 0
}

check_django_stable_upgrade() {
    if [ "${BETSY_DISABLE_AUTO_PIP_UPGRADE:-0}" = "1" ]; then
        return 0
    fi
    if [ -x "$VENV_PIP" ] && [ -x "$VENV_PYTHON" ]; then
        local before_ver after_ver
        before_ver=$("$VENV_PYTHON" -c "import django; print(django.get_version())" 2>/dev/null || echo "")
        "$VENV_PIP" install --upgrade \
            "Django>=6.1.4" \
            "gunicorn>=27.0.1" \
            "whitenoise>=6.12.0" \
            "django-axes>=9.1.0" \
            "cryptography>=51.0.1" \
            "urllib3>=2.8.0" \
            "requests>=2.34.2" \
            --quiet 2>/dev/null || true
        after_ver=$("$VENV_PYTHON" -c "import django; print(django.get_version())" 2>/dev/null || echo "")
        if [ -n "$before_ver" ] && [ -n "$after_ver" ] && [ "$before_ver" != "$after_ver" ]; then
            log_msg "Auto-upgraded Django stable release: ${before_ver} -> ${after_ver}. Restarting betsy-web.service..."
            sudo systemctl restart betsy-web || true
        fi
    fi
}

check_nightly_6am_upgrade() {
    if [ -t 0 ] || [ -n "${SSH_TTY:-}" ]; then
        return 0
    fi
    local est_hour
    est_hour=$(TZ="America/New_York" date +%H 2>/dev/null || echo "")
    if [ "$est_hour" = "06" ] && [ -x "$VENV_PYTHON" ] && [ -f "$REPO_DIR/nightly_system_upgrade.py" ]; then
        "$VENV_PYTHON" "$REPO_DIR/nightly_system_upgrade.py" --check-window || true
    fi
}

run_single_pass() {
    local now_ts fetch_err fetch_rc fetch_head_sha local_sha remote_sha
    now_ts=$(date +%s)

    fetch_err=$(git_fetch_branch 2>&1)
    fetch_rc=$?
    if [ "$fetch_rc" -ne 0 ]; then
        if [ $((now_ts - LAST_FETCH_ERR_LOG)) -ge 300 ] || [ "$RUN_ONCE" = "1" ]; then
            local clean_err
            clean_err=$(printf '%s' "$fetch_err" | sed -E 's#(https?://)[^/@]+@#\1***@#g' | tr '\n' ' ')
            log_msg "Warning: git fetch origin ${BRANCH} failed (rc=${fetch_rc}): ${clean_err}"
            LAST_FETCH_ERR_LOG=$now_ts
        fi
        return 1
    fi

    fetch_head_sha=$(git rev-parse FETCH_HEAD 2>/dev/null || echo "")
    if [ -n "$fetch_head_sha" ]; then
        git update-ref "refs/remotes/origin/$BRANCH" "$fetch_head_sha" 2>/dev/null || true
    fi

    local_sha=$(git rev-parse HEAD 2>/dev/null || echo "")
    remote_sha=$(git rev-parse "origin/$BRANCH" 2>/dev/null || echo "")

    if [ -z "$remote_sha" ] || [ -z "$local_sha" ] || [ "$local_sha" = "$remote_sha" ]; then
        return 0
    fi

    log_msg "Candidate commit on origin/${BRANCH}: ${local_sha:0:7} -> ${remote_sha:0:7}. Verifying fast-forward + cryptographic signature..."

    # SECURITY GATE 1: Block force-pushes / history rewrites
    if ! verify_fast_forward_only "$local_sha" "$remote_sha"; then
        return 2
    fi

    # SECURITY GATE 2: Require valid trusted GPG or SSH signature on tip commit
    if ! verify_trusted_commit "$remote_sha"; then
        return 3
    fi

    # SECURITY GATE 3: Also verify every new commit in the range if strict range mode is enabled
    if [ "${BETSY_VERIFY_ALL_COMMITS_IN_RANGE:-1}" = "1" ] && [ "$REQUIRE_SIGNED" = "1" ]; then
        local c_sha
        for c_sha in $(git rev-list "${local_sha}..${remote_sha}"); do
            if ! verify_trusted_commit "$c_sha"; then
                return 3
            fi
        done
    fi

    local req_changed=0 listener_code_changed=0 changed_files
    changed_files=$(git diff --name-only "$local_sha" "$remote_sha" || true)
    if printf '%s\n' "$changed_files" | grep -q '^requirements\.txt$'; then
        req_changed=1
    fi
    if printf '%s\n' "$changed_files" | grep -qE '^(slack_listener\.py|watchdog_ai_agent\.py|betsy_watchdog\.py|watchdog_playbook\.md)$'; then
        listener_code_changed=1
    fi
    if printf '%s\n' "$changed_files" | grep -qE '^(betsy-autopull\.sh|betsy-slack-listener\.service)$'; then
        log_msg "ℹ️ Notice: betsy-autopull.sh or systemd unit changed in git. Root-owned /usr/local/bin/betsy-autopull.sh and /etc/systemd/system/ are NOT auto-overwritten for security — update manually over SSH after review."
    fi

    # Fast-forward cleanly (never git reset --hard onto unverified/rewritten history)
    if git merge --ff-only "$remote_sha" >/dev/null 2>&1; then
        chmod 600 "$REPO_DIR/.env" "$REPO_DIR/.env.local" "$REPO_DIR/.env.modal" "$REPO_DIR/env.txt" 2>/dev/null || true
        log_msg "✅ Verified & fast-forwarded working copy to $(git rev-parse --short HEAD)."

        if [ "${BETSY_SKIP_SERVICE_RESTARTS:-0}" = "1" ]; then
            return 0
        fi

        if [ "$req_changed" -eq 1 ] && [ -x "$VENV_PIP" ]; then
            log_msg "Updating python dependencies from requirements.txt..."
            "$VENV_PIP" install --upgrade -r requirements.txt --quiet
        fi

        if [ "$listener_code_changed" -eq 1 ] && [ -f "/etc/systemd/system/betsy-slack-listener.service" ]; then
            if systemctl is-enabled betsy-slack-listener >/dev/null 2>&1 || systemctl is-active betsy-slack-listener >/dev/null 2>&1; then
                log_msg "Restarting betsy-slack-listener.service..."
                sudo systemctl restart betsy-slack-listener 2>/dev/null || log_msg "Warning: Failed to restart betsy-slack-listener.service."
            fi
        fi

        if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files betsy-web.service >/dev/null 2>&1; then
            log_msg "Restarting betsy-web.service..."
            sudo systemctl restart betsy-web || log_msg "Warning: Failed to restart betsy-web.service."
        fi
        return 0
    else
        log_msg "Error: git merge --ff-only ${remote_sha} failed (local working tree dirty or diverged)."
        return 4
    fi
}

main() {
    configure_ssh_transport
    cd "$REPO_DIR" || exit 1
    local sanitized_remote
    sanitized_remote=$(git remote get-url origin 2>/dev/null | sed -E 's#(https?://)[^/@]+@#\1***@#')
    log_msg "Starting hardened Betsy Auto-Pull for branch ${BRANCH} in ${REPO_DIR} (origin: ${sanitized_remote:-unknown}, require_signed=${REQUIRE_SIGNED}, sig_mode=${SIG_MODE}, pat_fetch=${ALLOW_PAT_FETCH})..."

    git config core.filemode false

    if [ "$RUN_ONCE" = "1" ]; then
        run_single_pass
        exit $?
    fi

    while true; do
        run_single_pass || true

        local now_ts
        now_ts=$(date +%s)
        if [ $((now_ts - LAST_DJANGO_CHECK)) -ge "$DJANGO_UPGRADE_INTERVAL" ]; then
            check_django_stable_upgrade
            LAST_DJANGO_CHECK=$now_ts
        fi
        check_nightly_6am_upgrade
        sleep "$CHECK_INTERVAL"
    done
}

main "$@"
