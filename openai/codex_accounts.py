#!/usr/bin/env python3
"""
Codex Account Manager & Automatic 429 Rate Limit Rotator

Manages multiple OpenAI ChatGPT logins for the Codex CLI stored in ~/.codex/accounts/.
When a 429 / usage limit error occurs:
  1. Alerts the user on Slack #betsy-knn.
  2. If additional accounts are configured, automatically swaps auth.json to the next fresh account.
  3. If all accounts are exhausted, alerts Slack #betsy-knn requesting manual re-login.

Usage:
  python3 codex_accounts.py status              # Show active login & account info
  python3 codex_accounts.py list                # List all saved accounts and cooldown status
  python3 codex_accounts.py save <name>         # Save current active login as <name> (e.g. account_1)
  python3 codex_accounts.py switch <name>       # Manually switch active login to <name>
  python3 codex_accounts.py test-alert          # Send a test alert to #betsy-knn
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
CODEX_DIR = Path.home() / ".codex"
ACCOUNTS_DIR = CODEX_DIR / "accounts"
AUTH_FILE = CODEX_DIR / "auth.json"
STATE_FILE = ACCOUNTS_DIR / "account_state.json"

RATE_LIMIT_MARKERS = (
    "429",
    "too many requests",
    "rate limit",
    "usage cap",
    "usage limit",
    "hit your usage limit",
    "insufficient_quota",
    "quota",
    "credit_balance_exhausted",
    "credits exhausted",
    "billing_hard_limit_reached",
    "exceeded your current quota",
    "exhausted your credits",
    "out of credits",
    "workspace is out of credits",
)


def ensure_accounts_dir():
    ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)


def load_state() -> dict:
    ensure_accounts_dir()
    if STATE_FILE.is_file():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"active_account": None, "cooldowns": {}, "history": []}


def save_state(state: dict):
    ensure_accounts_dir()
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception as exc:
        print(f"[codex_accounts] WARNING: Failed to write state file: {exc}", file=sys.stderr)


def get_account_id_from_file(file_path: Path) -> str | None:
    if not file_path.is_file():
        return None
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
        tokens = data.get("tokens") or {}
        return tokens.get("account_id") or data.get("account_id")
    except Exception:
        return None


def get_current_account_id() -> str | None:
    return get_account_id_from_file(AUTH_FILE)


def is_rate_limit_error(text: str) -> bool:
    if not text:
        return False
    text_lower = text.lower()
    return any(marker in text_lower for marker in RATE_LIMIT_MARKERS)


def list_accounts() -> list[dict]:
    ensure_accounts_dir()
    state = load_state()
    cooldowns = state.get("cooldowns", {})
    now = time.time()

    current_id = get_current_account_id()
    active_name_in_state = state.get("active_account")

    accounts = []
    account_files = sorted(ACCOUNTS_DIR.glob("*.json"))
    for f in account_files:
        if f.name in ("account_state.json", "account_current_backup.json") or f.name.endswith("_backup.json"):
            continue
        stem = f.stem
        acc_id = get_account_id_from_file(f)
        cooldown_until = cooldowns.get(stem, 0)
        is_cooling_down = cooldown_until > now

        # Active check: match file stem or match account_id
        is_active = (stem == active_name_in_state) or (acc_id and current_id and acc_id == current_id)

        accounts.append({
            "name": stem,
            "filename": f.name,
            "path": f,
            "account_id": acc_id,
            "is_active": is_active,
            "is_cooling_down": is_cooling_down,
            "cooldown_remaining_min": max(0, int((cooldown_until - now) / 60)) if is_cooling_down else 0,
            "modified_time": f.stat().st_mtime,
        })
    return accounts


def save_current_account(name: str) -> bool:
    ensure_accounts_dir()
    if not AUTH_FILE.is_file():
        print(f"[codex_accounts] ERROR: {AUTH_FILE} does not exist.", file=sys.stderr)
        return False

    target_file = ACCOUNTS_DIR / f"{name}.json"
    backup_file = ACCOUNTS_DIR / f"{name}_backup.json"

    # Backup existing if present
    if target_file.is_file():
        shutil.copy2(target_file, backup_file)

    shutil.copy2(AUTH_FILE, target_file)
    state = load_state()
    state["active_account"] = name
    save_state(state)

    acc_id = get_current_account_id()
    id_snippet = f" (ID: {acc_id[:8]}...)" if acc_id else ""
    print(f"[codex_accounts] Saved active login as '{name}'{id_snippet} -> {target_file}")
    return True


def sync_active_account():
    """Syncs ~/.codex/auth.json back to its account file in accounts/ so refreshed tokens are preserved."""
    if not AUTH_FILE.is_file():
        return
    state = load_state()
    active_name = state.get("active_account")
    if not active_name:
        # Try matching by account_id
        current_id = get_current_account_id()
        if current_id:
            for acc in list_accounts():
                if acc.get("account_id") == current_id:
                    active_name = acc["name"]
                    break

    if active_name:
        target_file = ACCOUNTS_DIR / f"{active_name}.json"
        try:
            shutil.copy2(AUTH_FILE, target_file)
        except Exception as exc:
            print(f"[codex_accounts] WARNING: Failed to sync active account '{active_name}': {exc}", file=sys.stderr)


def switch_account(name: str) -> bool:
    ensure_accounts_dir()
    # Normalize name (remove .json if provided)
    if name.endswith(".json"):
        name = name[:-5]

    target_file = ACCOUNTS_DIR / f"{name}.json"
    if not target_file.is_file():
        print(f"[codex_accounts] ERROR: Account file not found: {target_file}", file=sys.stderr)
        return False

    # 1. Sync current active file back to its profile first
    sync_active_account()

    # 2. Backup current auth.json before overwrite
    if AUTH_FILE.is_file():
        shutil.copy2(AUTH_FILE, ACCOUNTS_DIR / "account_current_backup.json")

    # 3. Copy target account to auth.json
    shutil.copy2(target_file, AUTH_FILE)

    # 4. Update state
    state = load_state()
    state["active_account"] = name
    state["history"] = state.get("history", [])[-20:] + [
        {"timestamp": time.time(), "action": "switch", "account": name}
    ]
    save_state(state)

    acc_id = get_account_id_from_file(target_file)
    id_snippet = f" (ID: {acc_id[:8]}...)" if acc_id else ""
    print(f"[codex_accounts] Successfully switched active Codex login to '{name}'{id_snippet}")
    return True


def mark_account_429(name: str, cooldown_hours: float = 2.0):
    state = load_state()
    cooldowns = state.get("cooldowns", {})
    cooldowns[name] = time.time() + (cooldown_hours * 3600)
    state["cooldowns"] = cooldowns
    save_state(state)


def get_next_available_account() -> dict | None:
    accounts = list_accounts()
    candidates = [
        acc for acc in accounts
        if not acc["is_active"] and not acc["is_cooling_down"]
    ]
    if not candidates:
        return None
    # Sort candidates by least recently used / modified time
    candidates.sort(key=lambda x: x["modified_time"])
    return candidates[0]


def send_slack_alert(message: str, channel: str = "betsy-knn") -> bool:
    post_slack_script = REPO_DIR / "post_slack.py"
    if not post_slack_script.is_file():
        print(f"[codex_accounts] WARNING: {post_slack_script} not found; cannot send Slack alert.", file=sys.stderr)
        return False

    cmd = [sys.executable, str(post_slack_script), message, channel]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode == 0:
            print(f"[codex_accounts] Slack alert posted to #{channel}.", file=sys.stderr)
            return True
        else:
            print(f"[codex_accounts] Slack alert exited code {proc.returncode}: {proc.stderr.strip()}", file=sys.stderr)
            return False
    except Exception as exc:
        print(f"[codex_accounts] Exception posting Slack alert: {exc}", file=sys.stderr)
        return False


def handle_rate_limit(error_text: str = "", model: str = "gpt-6-astra") -> bool:
    """
    Handles a Codex 429 rate limit / quota exhaustion:
    1. Detects current active account name.
    2. Marks it with a cooldown.
    3. Finds the next available fresh account from ~/.codex/accounts/.
    4. If found:
       - Switches to the new account.
       - Sends Slack notification on #betsy-knn.
       - Returns True (caller can retry execution).
    5. If no other account available:
       - Sends urgent Slack alert on #betsy-knn requesting manual re-login.
       - Returns False.
    """
    state = load_state()
    current_acc = state.get("active_account")
    current_id = get_current_account_id()

    if not current_acc:
        # Match by ID
        for acc in list_accounts():
            if acc.get("account_id") == current_id:
                current_acc = acc["name"]
                break
        if not current_acc:
            current_acc = f"account_id_{current_id[:8]}" if current_id else "primary"

    # Mark current account on cooldown
    mark_account_429(current_acc, cooldown_hours=2.0)

    next_acc = get_next_available_account()
    if next_acc:
        next_name = next_acc["name"]
        print(f"[codex_accounts] 429 on '{current_acc}'. Swapping to fresh account '{next_name}'...", file=sys.stderr)
        switched = switch_account(next_name)
        if switched:
            msg = (
                f"⚠️ *Codex Rate Limit (429)* on model `{model}`.\n"
                f"• Rate-limited account: `{current_acc}`\n"
                f"• Automatically rotated to: `{next_name}`\n"
                f"• Retrying analysis now..."
            )
            send_slack_alert(msg, channel="betsy-knn")
            return True

    # No alternate account available
    all_accounts = list_accounts()
    count = len(all_accounts)
    msg = (
        f"🚨 *Codex 429 Rate Limit Alert (#betsy-knn)*\n"
        f"Codex encountered a 429 / usage quota limit using `{model}` on account `{current_acc}`.\n"
        f"• Accounts registered in `~/.codex/accounts/`: {count}\n"
        f"• Status: No other fresh accounts available (all in cooldown or none configured).\n"
        f"• *Action Required*: Please run `codex logout && codex login` on the machine with a fresh account, "
        f"or save other account credentials to `~/.codex/accounts/`.\n"
        f"• Error snippet: `{error_text[:200].strip() if error_text else 'Rate limit exceeded (429)'}`"
    )
    send_slack_alert(msg, channel="betsy-knn")
    return False


def main():
    parser = argparse.ArgumentParser(description="Codex Account Manager")
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("status", help="Show active login status")
    subparsers.add_parser("list", help="List all saved accounts")

    p_save = subparsers.add_parser("save", help="Save current login as named profile")
    p_save.add_argument("name", help="Account profile name, e.g. account_1, account_2")

    p_switch = subparsers.add_parser("switch", help="Switch active login to named profile")
    p_switch.add_argument("name", help="Account profile name to switch to")

    p_test = subparsers.add_parser("test-alert", help="Send a test alert to #betsy-knn")
    p_test.add_argument("--dry-run", action="store_true", help="Print instead of sending")

    p_handle = subparsers.add_parser("handle-429", help="Trigger 429 handler (for scripts)")
    p_handle.add_argument("--error", default="", help="Error output snippet")
    p_handle.add_argument("--model", default="gpt-6-astra", help="Model name")

    args = parser.parse_args()

    if args.command == "status":
        state = load_state()
        current_id = get_current_account_id()
        proc = subprocess.run(["codex", "login", "status"], capture_output=True, text=True)
        login_status = proc.stdout.strip()
        print("Codex CLI Status:")
        print(f"  Login: {login_status}")
        print(f"  Active Profile Name: {state.get('active_account') or 'unset'}")
        print(f"  ChatGPT Account ID: {current_id or 'unknown'}")
        print(f"  Auth File: {AUTH_FILE}")

    elif args.command == "list":
        accounts = list_accounts()
        if not accounts:
            print("No saved account profiles found in ~/.codex/accounts/.")
            print("To save your current login: python3 codex_accounts.py save account_1")
            return
        print(f"Registered Codex Accounts ({len(accounts)}):")
        for acc in accounts:
            active_marker = " [ACTIVE]" if acc["is_active"] else ""
            cooldown_marker = f" (429 COOLDOWN: {acc['cooldown_remaining_min']}m remaining)" if acc["is_cooling_down"] else " (ready)"
            acc_id = acc["account_id"]
            id_str = f"ID: {acc_id[:8]}..." if acc_id else "ID: unknown"
            print(f"  • {acc['name']}: {id_str}{active_marker}{cooldown_marker}")

    elif args.command == "save":
        success = save_current_account(args.name)
        sys.exit(0 if success else 1)

    elif args.command == "switch":
        success = switch_account(args.name)
        sys.exit(0 if success else 1)

    elif args.command == "test-alert":
        msg = "🧪 *Codex Account Manager Test Alert*: Slack integration to #betsy-knn is operating properly."
        if args.dry_run:
            print(f"[dry-run] Would send to betsy-knn: {msg}")
        else:
            success = send_slack_alert(msg, channel="betsy-knn")
            sys.exit(0 if success else 1)

    elif args.command == "handle-429":
        rotated = handle_rate_limit(error_text=args.error, model=args.model)
        sys.exit(0 if rotated else 1)

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
