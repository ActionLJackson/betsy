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


WATCHDOG_SLACK_CHANNEL = os.environ.get("BETSY_WATCHDOG_CHANNEL", "betsy-watchfrog")


def _read_saved_channel_ts(channel: str = WATCHDOG_SLACK_CHANNEL) -> str | None:
    ch_clean = channel.lstrip("#").strip()
    for base in (REPO_DIR, BASE_DIR, Path.cwd()):
        ts_file = base / f"slack-msg-ts-{ch_clean}.txt"
        if ts_file.is_file():
            try:
                raw = ts_file.read_text(encoding="utf-8").strip()
                m = re.search(r"([0-9]+\.[0-9]+)", raw)
                if m:
                    return m.group(1)
            except Exception:
                pass
    return None


def send_slack_alert(message: str, channel: str = WATCHDOG_SLACK_CHANNEL) -> tuple[bool, str | None]:
    post_slack_script = REPO_DIR / "post_slack.py"
    if not post_slack_script.is_file():
        print(f"[codex_accounts] WARNING: {post_slack_script} not found; cannot send Slack alert.", file=sys.stderr)
        return False, None

    cmd = [sys.executable, str(post_slack_script), message, channel]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, cwd=str(REPO_DIR))
        if proc.returncode == 0:
            m = re.search(r"at ts ([0-9]+\.[0-9]+)", proc.stdout or "")
            ts = m.group(1) if m else _read_saved_channel_ts(channel)
            print(f"[codex_accounts] Slack alert posted to #{channel} (ts={ts}).", file=sys.stderr)
            return True, ts
        else:
            print(f"[codex_accounts] Slack alert exited code {proc.returncode}: {proc.stderr.strip()}", file=sys.stderr)
            return False, None
    except Exception as exc:
        print(f"[codex_accounts] Exception posting Slack alert: {exc}", file=sys.stderr)
        return False, None


def delete_slack_alert(ts: str, channel: str = WATCHDOG_SLACK_CHANNEL) -> bool:
    if not ts:
        return False
    post_slack_script = REPO_DIR / "post_slack.py"
    if not post_slack_script.is_file():
        return False
    cmd = [sys.executable, str(post_slack_script), "--delete-ts", str(ts), "-c", channel]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, cwd=str(REPO_DIR))
        if proc.returncode == 0:
            print(f"[codex_accounts] Deleted previous Codex warning message from #{channel} (ts={ts}).", file=sys.stderr)
            return True
    except Exception as exc:
        print(f"[codex_accounts] Warning deleting Slack alert ts={ts}: {exc}", file=sys.stderr)
    return False


def _delete_recent_codex_warnings_from_channel(channel_name: str = WATCHDOG_SLACK_CHANNEL, max_delete: int = 5) -> int:
    """Deletes the last saved warning message timestamp in #betsy-watchfrog."""
    deleted = 0
    saved_ts = _read_saved_channel_ts(channel_name)
    if saved_ts and delete_slack_alert(saved_ts, channel=channel_name):
        deleted += 1
    return deleted


def mark_codex_working() -> bool:
    """
    Called when a Codex CLI invocation succeeds.
    If a Codex rate-limit / quota warning was active:
      1. Sends a message that codex rate-limit has been reset to #betsy-watchfrog
      2. Resets warning_sent = False so a future outage can alert once again.
      3. Clears cooldown on the active account.
    """
    import fcntl
    ensure_accounts_dir()
    lock_file = ACCOUNTS_DIR / "account_state.lock"
    with lock_file.open("a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            state = load_state()
            had_warning = bool(state.get("warning_sent") or state.get("last_warning_ts") or state.get("active_warning_messages"))
            active_acc = state.get("active_account")
            cooldowns = state.get("cooldowns") or {}
            had_cooldown = bool(active_acc and active_acc in cooldowns)
            if not had_warning and not had_cooldown:
                return False

            # Delete tracked warning messages
            deleted_any = False
            msgs = list(state.get("active_warning_messages") or [])
            last_ts = state.get("last_warning_ts")
            if last_ts and not any(m.get("ts") == last_ts for m in msgs):
                msgs.append({"channel": state.get("last_warning_channel") or WATCHDOG_SLACK_CHANNEL, "ts": last_ts})

            for item in msgs:
                ts = item.get("ts")
                ch = item.get("channel") or WATCHDOG_SLACK_CHANNEL
                if ts and delete_slack_alert(ts, channel=ch):
                    deleted_any = True

            if had_warning and not deleted_any:
                _delete_recent_codex_warnings_from_channel(WATCHDOG_SLACK_CHANNEL, max_delete=1)

            state["warning_sent"] = False
            state["last_warning_ts"] = None
            state["active_warning_messages"] = []
            if active_acc and active_acc in cooldowns:
                cooldowns.pop(active_acc, None)
                state["cooldowns"] = cooldowns
            save_state(state)
            return True
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def handle_rate_limit(error_text: str = "", model: str = "gpt-6-astra") -> bool:
    """
    Handles a Codex 429 rate limit / quota exhaustion:
    1. Detects current active account name.
    2. Marks it with a cooldown.
    3. Finds the next available fresh account from ~/.codex/accounts/.
    4. If found:
       - Switches to the new account.
       - Sends Slack notification on #betsy-knn (at most once per rotation).
       - Returns True (caller can retry execution).
    5. If no other account available:
       - Sends urgent Slack alert on #betsy-knn ONE TIME ONLY and stops sending duplicates.
       - Stores the Slack message ts so mark_codex_working() can delete it once Codex recovers.
       - Returns False.
    """
    import fcntl
    ensure_accounts_dir()
    lock_file = ACCOUNTS_DIR / "account_state.lock"
    with lock_file.open("a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            state = load_state()
            current_acc = state.get("active_account")
            current_id = get_current_account_id()

            if not current_acc:
                for acc in list_accounts():
                    if acc.get("account_id") == current_id:
                        current_acc = acc["name"]
                        break
                if not current_acc:
                    current_acc = f"account_id_{current_id[:8]}" if current_id else "primary"

            # Mark current account on cooldown
            cooldowns = state.get("cooldowns", {})
            cooldowns[current_acc] = time.time() + (2.0 * 3600)
            state["cooldowns"] = cooldowns
            save_state(state)

            next_acc = get_next_available_account()
            if next_acc:
                next_name = next_acc["name"]
                print(f"[codex_accounts] 429 on '{current_acc}'. Swapping to fresh account '{next_name}'...", file=sys.stderr)
                switched = switch_account(next_name)
                if switched:
                    state = load_state()
                    if not state.get("warning_sent"):
                        msg = (
                            "🐸 *Betsy Status Update*\n"
                            "⚠️ Our OpenAI grading account hit a temporary usage limit — we've automatically switched to our backup account and are continuing normally."
                        )
                        ok, ts = send_slack_alert(msg, channel=WATCHDOG_SLACK_CHANNEL)
                        if ok:
                            state["warning_sent"] = True
                            state["last_warning_ts"] = ts
                            state["last_warning_channel"] = WATCHDOG_SLACK_CHANNEL
                            if ts:
                                state["active_warning_messages"] = (state.get("active_warning_messages") or []) + [
                                    {"channel": WATCHDOG_SLACK_CHANNEL, "ts": ts, "sent_at": time.time()}
                                ]
                            save_state(state)
                    return True

            # No alternate account available — send ONE warning and then stop
            state = load_state()
            if state.get("warning_sent"):
                print(
                    f"[codex_accounts] Codex warning already sent once for current outage "
                    f"(ts={state.get('last_warning_ts')}); suppressing duplicate Slack alert.",
                    file=sys.stderr,
                )
                return False

            all_accounts = list_accounts()
            count = len(all_accounts)
            print(
                f"[codex_accounts] All {count} Codex account(s) rate-limited on {model} ({current_acc}): "
                f"{error_text[:200].strip() if error_text else 'Rate limit exceeded (429)'}",
                file=sys.stderr,
            )
            msg = (
                "🐸 *Betsy Status Update*\n"
                "⚠️ Our OpenAI pick-grading feed hit its temporary usage cap and is cooling down. "
                "Gemini and Claude AI write-ups are still running normally in the meantime."
            )
            ok, ts = send_slack_alert(msg, channel=WATCHDOG_SLACK_CHANNEL)
            if ok:
                state["warning_sent"] = True
                state["last_warning_ts"] = ts
                state["last_warning_channel"] = WATCHDOG_SLACK_CHANNEL
                if ts:
                    state["active_warning_messages"] = (state.get("active_warning_messages") or []) + [
                        {"channel": WATCHDOG_SLACK_CHANNEL, "ts": ts, "sent_at": time.time()}
                    ]
                save_state(state)
            return False
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def main():
    parser = argparse.ArgumentParser(description="Codex Account Manager")
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("status", help="Show active login status")
    subparsers.add_parser("list", help="List all saved accounts")

    p_save = subparsers.add_parser("save", help="Save current login as named profile")
    p_save.add_argument("name", help="Account profile name, e.g. account_1, account_2")

    p_switch = subparsers.add_parser("switch", help="Switch active login to named profile")
    p_switch.add_argument("name", help="Account profile name to switch to")

    p_test = subparsers.add_parser("test-alert", help="Send a test alert to #betsy-watchfrog")
    p_test.add_argument("--dry-run", action="store_true", help="Print instead of sending")

    p_handle = subparsers.add_parser("handle-429", help="Trigger 429 handler (for scripts)")
    p_handle.add_argument("--error", default="", help="Error output snippet")
    p_handle.add_argument("--model", default="gpt-6-astra", help="Model name")

    subparsers.add_parser("mark-working", help="Mark Codex as online/working and delete the last warning message from Slack")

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
        msg = "🐸 *Betsy Status Update*\n✅ OpenAI grading feed test check — everything is running smoothly!"
        if args.dry_run:
            print(f"[dry-run] Would send to {WATCHDOG_SLACK_CHANNEL}: {msg}")
        else:
            success, _ = send_slack_alert(msg, channel=WATCHDOG_SLACK_CHANNEL)
            sys.exit(0 if success else 1)

    elif args.command == "handle-429":
        rotated = handle_rate_limit(error_text=args.error, model=args.model)
        sys.exit(0 if rotated else 1)

    elif args.command == "mark-working":
        mark_codex_working()
        sys.exit(0)

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
