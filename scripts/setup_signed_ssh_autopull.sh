#!/usr/bin/env bash
# scripts/setup_signed_ssh_autopull.sh
# ====================================
# Locks down a clean Betsy Linux VM so it pulls code ONLY via:
#   1. Read-only Ed25519 SSH Deploy Key direct from GitHub (zero PATs on the VM)
#   2. Pinned GitHub SSH host keys (no StrictHostKeyChecking=no)
#   3. Strict GPG and/or SSH commit signature verification pinned in root-owned /etc/betsy/
#   4. Strict fast-forward-only merges (blocks force-pushes / master3 history rewrites)
#   5. Root-owned immutable /usr/local/bin/betsy-autopull.sh (no git-to-root escalation)
#
# Usage:
#   # With a GPG public key exported from your trusted local machine (`gpg --armor --export <KEY_ID> > joe_gpg.pub`):
#   bash scripts/setup_signed_ssh_autopull.sh --gpg-pub /path/to/joe_gpg.pub
#
#   # Or with an SSH signing public key from your trusted local machine (`~/.ssh/id_ed25519_signing.pub`):
#   bash scripts/setup_signed_ssh_autopull.sh --ssh-signer-pub /path/to/id_ed25519_signing.pub --signer-email pickalerts@gmail.com
#
#   # You can also pass BOTH --gpg-pub and --ssh-signer-pub!

set -euo pipefail

REPO_DIR="${REPO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
GITHUB_SSH_URL="${BETSY_GITHUB_SSH_URL:-git@github.com:ActionLJackson/betsy.git}"
DEPLOY_KEY="${HOME}/.ssh/betsy_deploy_ro"
KNOWN_HOSTS="${HOME}/.ssh/known_hosts"
GPG_PUB=""
SSH_SIGNER_PUB=""
SIGNER_EMAIL="pickalerts@gmail.com"
SIG_MODE="auto"

while [ "$#" -gt 0 ]; do
    case "$1" in
        --gpg-pub)        GPG_PUB="${2:-}"; shift 2 ;;
        --ssh-signer-pub) SSH_SIGNER_PUB="${2:-}"; shift 2 ;;
        --signer-email)   SIGNER_EMAIL="${2:-}"; shift 2 ;;
        --sig-mode)       SIG_MODE="${2:-auto}"; shift 2 ;;
        --repo-dir)       REPO_DIR="${2:-$REPO_DIR}"; shift 2 ;;
        -h|--help)
            sed -n '2,22p' "$0"
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 2
            ;;
    esac
done

if [ -z "$GPG_PUB" ] && [ -z "$SSH_SIGNER_PUB" ]; then
    echo "❌ You must supply --gpg-pub <file> and/or --ssh-signer-pub <file>." >&2
    echo "   On your local Mac/workstation, export your signing public key:" >&2
    echo "     GPG: gpg --armor --export <YOUR_KEY_ID> > joe_gpg.pub" >&2
    echo "     SSH: cp ~/.ssh/id_ed25519_signing.pub joe_ssh_signer.pub" >&2
    exit 1
fi

echo "1️⃣ Generating dedicated READ-ONLY Ed25519 GitHub Deploy Key (${DEPLOY_KEY})..."
mkdir -p "${HOME}/.ssh"
chmod 700 "${HOME}/.ssh"
if [ ! -f "$DEPLOY_KEY" ]; then
    ssh-keygen -t ed25519 -N "" -C "betsy-vm-readonly-deploy-$(hostname)" -f "$DEPLOY_KEY"
fi
chmod 600 "$DEPLOY_KEY"
chmod 644 "${DEPLOY_KEY}.pub"

echo "2️⃣ Pinning official GitHub SSH host keys into ${KNOWN_HOSTS}..."
touch "$KNOWN_HOSTS"
chmod 644 "$KNOWN_HOSTS"
if ! grep -q '^github\.com ' "$KNOWN_HOSTS"; then
    ssh-keyscan -t ed25519,rsa github.com >> "$KNOWN_HOSTS" 2>/dev/null || true
fi

echo "3️⃣ Switching git origin to SSH (${GITHUB_SSH_URL}) and removing PATs from local .env files..."
cd "$REPO_DIR"
git remote set-url origin "$GITHUB_SSH_URL"
for env_f in "${REPO_DIR}/.env" "${REPO_DIR}/.env.local"; do
    if [ -f "$env_f" ]; then
        if grep -qE '^[[:space:]]*(export[[:space:]]+)?(AZURE_DEVOPS_PAT|GITHUB_PAT|GITHUB_TOKEN|GH_TOKEN)=' "$env_f"; then
            cp "$env_f" "${env_f}.pre-ssh-lockdown.bak"
            chmod 600 "${env_f}.pre-ssh-lockdown.bak"
            grep -vE '^[[:space:]]*(export[[:space:]]+)?(AZURE_DEVOPS_PAT|GITHUB_PAT|GITHUB_TOKEN|GH_TOKEN)=' "$env_f" > "${env_f}.tmp" || true
            mv "${env_f}.tmp" "$env_f"
            chmod 600 "$env_f"
            echo "   Stripped PAT variables from ${env_f} (backup saved with mode 600; delete backup once verified)."
        fi
    fi
done

echo "4️⃣ Installing root-owned commit-signing trust anchors in /etc/betsy/..."
sudo mkdir -p /etc/betsy
sudo chown root:root /etc/betsy
sudo chmod 755 /etc/betsy

if [ -n "$GPG_PUB" ]; then
    if [ ! -f "$GPG_PUB" ]; then
        echo "❌ GPG public key file not found: $GPG_PUB" >&2
        exit 1
    fi
    TMP_GNUPG="$(mktemp -d /tmp/betsy-gpg-setup.XXXXXX)"
    chmod 700 "$TMP_GNUPG"
    gpg --homedir "$TMP_GNUPG" --batch --import "$GPG_PUB"
    FPRS="$(gpg --homedir "$TMP_GNUPG" --batch --with-colons --fingerprint | awk -F: '$1 == "fpr" {print $10}')"
    if [ -z "$FPRS" ]; then
        rm -rf "$TMP_GNUPG"
        echo "❌ Failed to extract GPG fingerprint from ${GPG_PUB}" >&2
        exit 1
    fi
    sudo cp "$GPG_PUB" /etc/betsy/trusted_signers.gpg
    printf '%s\n' "$FPRS" | sudo tee /etc/betsy/trusted_fingerprints.txt >/dev/null
    sudo chown root:root /etc/betsy/trusted_signers.gpg /etc/betsy/trusted_fingerprints.txt
    sudo chmod 644 /etc/betsy/trusted_signers.gpg /etc/betsy/trusted_fingerprints.txt
    rm -rf "$TMP_GNUPG"
    echo "   ✅ Pinned GPG fingerprint(s) in /etc/betsy/trusted_fingerprints.txt:"
    sed 's/^/      /' /etc/betsy/trusted_fingerprints.txt
fi

if [ -n "$SSH_SIGNER_PUB" ]; then
    if [ ! -f "$SSH_SIGNER_PUB" ]; then
        echo "❌ SSH signing public key file not found: $SSH_SIGNER_PUB" >&2
        exit 1
    fi
    PUB_LINE="$(cat "$SSH_SIGNER_PUB")"
    printf '%s namespaces="git" %s\n' "$SIGNER_EMAIL" "$PUB_LINE" | sudo tee /etc/betsy/allowed_signers >/dev/null
    sudo chown root:root /etc/betsy/allowed_signers
    sudo chmod 644 /etc/betsy/allowed_signers
    echo "   ✅ Pinned SSH signer in /etc/betsy/allowed_signers (${SIGNER_EMAIL})."
fi

echo "5️⃣ Writing root-owned /etc/betsy/autopull.env and installing immutable /usr/local/bin/betsy-autopull.sh..."
sudo tee /etc/betsy/autopull.env >/dev/null << EOF
# Root-owned immutable autopull security policy (NEVER sourced from git repo)
BETSY_AUTOPULL_BRANCH=master3
BETSY_REQUIRE_SIGNED_COMMIT=1
BETSY_VERIFY_ALL_COMMITS_IN_RANGE=1
BETSY_SIG_MODE=${SIG_MODE}
BETSY_ALLOW_PAT_FETCH=0
BETSY_ALLOWED_REMOTE_REGEX='^git@github\.com:ActionLJackson/betsy(\.git)?$'
BETSY_DEPLOY_SSH_KEY=${DEPLOY_KEY}
BETSY_SSH_KNOWN_HOSTS=${KNOWN_HOSTS}
BETSY_GPG_KEYRING=/etc/betsy/trusted_signers.gpg
BETSY_TRUSTED_FINGERPRINTS=/etc/betsy/trusted_fingerprints.txt
BETSY_SSH_ALLOWED_SIGNERS=/etc/betsy/allowed_signers
EOF
sudo chown root:root /etc/betsy/autopull.env
sudo chmod 644 /etc/betsy/autopull.env

sudo cp "${REPO_DIR}/betsy-autopull.sh" /usr/local/bin/betsy-autopull.sh
sudo chown root:root /usr/local/bin/betsy-autopull.sh
sudo chmod 755 /usr/local/bin/betsy-autopull.sh

echo ""
echo "=========================================================================="
echo "🔑 NEXT STEP: Add this READ-ONLY Deploy Key on GitHub:"
echo "   https://github.com/ActionLJackson/betsy/settings/keys"
echo "   (LEAVE 'Allow write access' UNCHECKED!)"
echo "--------------------------------------------------------------------------"
cat "${DEPLOY_KEY}.pub"
echo "--------------------------------------------------------------------------"
echo "Then test SSH auth and run one verified autopull pass:"
echo "   ssh -i ${DEPLOY_KEY} -o IdentitiesOnly=yes -T git@github.com"
echo "   BETSY_AUTOPULL_ONCE=1 /usr/local/bin/betsy-autopull.sh"
echo "   sudo systemctl restart betsy-autopull"
echo "=========================================================================="
