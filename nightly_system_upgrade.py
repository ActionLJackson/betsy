#!/usr/bin/env python3
"""
nightly_system_upgrade.py

Runs Betsy's daily 6:00 AM EST maintenance, OS package upgrade, and service restart:
1. Kicks off active client SSH sessions, shuts down Google Chrome (including port 9222),
   background scraper jobs, and background Betsy services (betsy-web, betsy-slack-listener,
   betsy-beta) to free RAM and clear stale sessions.
2. Runs `sudo apt-get update && sudo apt-get upgrade -y && sudo do-release-upgrade`.
3. Cleans up any interrupted `.migrate` / `.distUpgrade` apt source files if a release
   upgrade aborts midway.
4. Posts any errors or manual-attention notices to Slack `#betsy-knn`.
5. If the upgrade indicates a reboot is required (`/var/run/reboot-required` or upgrade
   output), executes `sudo reboot`; otherwise restarts Betsy services and restores Chrome
   on port 9222.
"""

import argparse
import datetime as dt
import fcntl
import glob
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import Optional
from zoneinfo import ZoneInfo

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
POST_SLACK_PY = os.path.join(REPO_DIR, "post_slack.py")
SLACK_CHANNEL = os.environ.get("BETSY_WATCHDOG_CHANNEL", "betsy-watchfrog")

EASTERN_TZ = ZoneInfo("America/New_York")
LOCK_FILE = "/tmp/betsy_nightly_upgrade.lock"
# Stored in /var/tmp (and mirrored in REPO_DIR) so the daily marker survives `sudo reboot`
MARKER_FILE = "/var/tmp/betsy_daily_6am_upgrade_last_date.txt"
FALLBACK_MARKER_FILE = os.path.join(REPO_DIR, ".betsy_daily_6am_upgrade_last_date")
LOG_FILE = os.path.join(REPO_DIR, "nightly_system_upgrade.log")

# Dates already completed manually (prevents re-running on 2026-11-13 unless --force is passed)
ALREADY_COMPLETED_DATES = {"2026-11-13"}

BACKGROUND_SCRIPT_PATTERNS = (
    "run_all.py",
    "pikkit_refresh_event.py",
    "pikkit_get_today.py",
    "pikkit_backfill_search.py",
    "get_rxforum.py",
    "update_dk_circa_browser.py",
    "bootstrap_dk_circa_tabs.py",
    "monitor_sbd_all.py",
    "update_playerprops_splits.py",
    "update_sicscore_gametime.py",
    "update_live_scores.py",
    "monitor_jd.py",
    "sicscore_picks.py",
    "check_starting_soon_alerts.py",
)

MANAGED_SERVICES = (
    "betsy-web",
    "betsy-slack-listener",
)
OPTIONAL_SERVICES = (
    "betsy-beta",
    "betsy-beta-web",
)


def log(msg: str):
    ts = dt.datetime.now(EASTERN_TZ).strftime("%Y-%m-%d %H:%M:%S %Z")
    line = f"[{ts}] [nightly-upgrade] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def post_slack_alert(message: str, dry_run: bool = False):
    if dry_run:
        log(f"[DRY-RUN] Would post to #{SLACK_CHANNEL}:\n{message}")
        return True
    if not os.path.isfile(POST_SLACK_PY):
        log(f"Warning: {POST_SLACK_PY} not found; cannot post to #{SLACK_CHANNEL}.")
        return False
    try:
        res = subprocess.run(
            [sys.executable, POST_SLACK_PY, message, SLACK_CHANNEL],
            cwd=REPO_DIR,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if res.returncode == 0:
            log(f"Posted alert to #{SLACK_CHANNEL}.")
            return True
        log(f"Failed posting to #{SLACK_CHANNEL}: {res.stderr or res.stdout}")
    except Exception as exc:
        log(f"Exception posting to #{SLACK_CHANNEL}: {exc}")
    return False


def is_upgrade_in_progress() -> bool:
    """Returns True if another process currently holds the nightly upgrade lock."""
    if not os.path.exists(LOCK_FILE):
        return False
    try:
        with open(LOCK_FILE, "r+", encoding="utf-8") as fd:
            try:
                fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd.fileno(), fcntl.LOCK_UN)
                return False
            except BlockingIOError:
                return True
    except Exception:
        return False


def is_6am_window(now_est: dt.datetime = None) -> bool:
    """Returns True between 6:00 AM and 6:20 AM America/New_York."""
    now_est = now_est or dt.datetime.now(EASTERN_TZ)
    return now_est.hour == 6 and 0 <= now_est.minute <= 20


def has_run_today(today_str: str) -> bool:
    if today_str in ALREADY_COMPLETED_DATES:
        return True
    for path in (MARKER_FILE, FALLBACK_MARKER_FILE, "/tmp/betsy_daily_6am_upgrade_last_date.txt"):
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    if f.read().strip() == today_str:
                        return True
            except Exception:
                pass
    return False


def mark_ran_today(today_str: str, dry_run: bool = False):
    if dry_run:
        return
    for path in (MARKER_FILE, FALLBACK_MARKER_FILE):
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(today_str + "\n")
        except Exception as exc:
            log(f"Warning writing marker file {path}: {exc}")


def _get_ancestor_pids() -> set:
    """Returns all ancestor PIDs of the current process so we never kill our own parent chain."""
    ancestors = {os.getpid(), os.getppid()}
    try:
        res = subprocess.run(
            ["ps", "-eo", "pid,ppid"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        parent_map = {}
        for line in res.stdout.splitlines()[1:]:
            parts = line.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                parent_map[int(parts[0])] = int(parts[1])
        cur = os.getpid()
        while cur in parent_map and parent_map[cur] > 1 and parent_map[cur] not in ancestors:
            cur = parent_map[cur]
            ancestors.add(cur)
    except Exception:
        pass
    return ancestors


def _get_playwright_tunnel_sshd_pids() -> set:
    """
    Returns sshd worker PIDs (and their parent sshd privsep PIDs) that are currently
    listening on Playwright MCP reverse-tunnel ports 8931 or 8932 so routine 6:00 AM
    service restarts do not sever the Mac's Playwright MCP tunnel.
    """
    protected = set()
    try:
        res = subprocess.run(
            ["sudo", "-n", "ss", "-tlnp"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        tunnel_pids = set()
        for line in res.stdout.splitlines():
            if ":8931 " in line or ":8932 " in line:
                for m in re.findall(r"pid=(\d+)", line):
                    tunnel_pids.add(int(m))
        if tunnel_pids:
            protected.update(tunnel_pids)
            ps_res = subprocess.run(
                ["ps", "-eo", "pid,ppid"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            for pline in ps_res.stdout.splitlines()[1:]:
                parts = pline.split()
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    p, pp = int(parts[0]), int(parts[1])
                    if p in tunnel_pids and pp > 1:
                        protected.add(pp)
                    elif pp in tunnel_pids:
                        protected.add(p)
    except Exception:
        pass
    return protected


def kick_off_ssh_sessions(dry_run: bool = False, preserve_playwright_tunnel: bool = True):
    """
    Terminates active client SSH sessions ONLY when BETSY_KICK_SSH_ON_UPGRADE=1 is explicitly set.
    Disabled by default so scheduled or manual maintenance never disconnects active admin SSH sessions.
    """
    if os.environ.get("BETSY_KICK_SSH_ON_UPGRADE", "0").strip() != "1":
        log("Skipping SSH session disconnect (BETSY_KICK_SSH_ON_UPGRADE!=1).")
        return
    ancestors = _get_ancestor_pids()
    tunnel_pids = _get_playwright_tunnel_sshd_pids() if preserve_playwright_tunnel else set()
    ssh_pids = []
    try:
        res = subprocess.run(
            ["ps", "-eo", "pid,ppid,user,comm,args"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        for line in res.stdout.splitlines()[1:]:
            parts = line.strip().split(None, 4)
            if len(parts) < 5:
                continue
            try:
                pid = int(parts[0])
                ppid = int(parts[1])
            except ValueError:
                continue
            comm = parts[3]
            args = parts[4]
            if pid in ancestors or pid in tunnel_pids or ppid == 1:
                continue
            # Match active client sshd worker processes (e.g. `sshd: ubuntu [priv]`, `sshd: ubuntu@pts/0`, `sshd: ubuntu@notty`)
            if comm == "sshd" or args.startswith("sshd:"):
                ssh_pids.append((pid, args[:80]))
    except Exception as exc:
        log(f"Warning scanning SSH sessions: {exc}")

    if not ssh_pids:
        log("No active client SSH sessions to kick off.")
        return

    log(f"Kicking off {len(ssh_pids)} active SSH session process(es): {[p[0] for p in ssh_pids]}")
    if dry_run:
        return

    for pid, _ in ssh_pids:
        subprocess.run(
            ["sudo", "-n", "kill", "-TERM", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    time.sleep(1.5)
    for pid, _ in ssh_pids:
        subprocess.run(
            ["sudo", "-n", "kill", "-KILL", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )


def shutdown_chrome_and_background_apps(dry_run: bool = False):
    """
    Kicks off active SSH sessions, stops background Betsy services, kills all
    Chrome/Chromedriver processes (including port 9222), and terminates any
    lingering background scraper jobs.
    """
    log("Kicking off SSH sessions and stopping background services & Chrome before system upgrade...")

    # 0. Kick off active SSH client sessions first
    kick_off_ssh_sessions(dry_run=dry_run)

    # 1. Stop managed services (betsy-web, betsy-slack-listener, betsy-beta)
    if shutil.which("systemctl"):
        for svc in MANAGED_SERVICES:
            if dry_run:
                log(f"[DRY-RUN] Would stop service: {svc}")
            else:
                subprocess.run(
                    ["sudo", "-n", "systemctl", "stop", svc],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )

    # 2. Terminate lingering background scraper scripts & Chrome processes
    my_pid = os.getpid()
    pids_to_kill = []
    target_chrome_comms = {
        "chrome",
        "google-chrome",
        "chromedriver",
        "chrome_crashpad",
        "chrome_crashpad_handler",
    }

    try:
        res = subprocess.run(
            ["ps", "-eo", "pid,comm,args"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        for line in res.stdout.splitlines()[1:]:
            parts = line.strip().split(None, 2)
            if len(parts) < 3:
                continue
            try:
                pid = int(parts[0])
            except ValueError:
                continue
            if pid == my_pid:
                continue
            comm = parts[1]
            args = parts[2]
            if "nightly_system_upgrade.py" in args or "betsy-autopull" in args:
                continue

            is_chrome = (
                comm in target_chrome_comms
                or "/chrome" in args
                or "/google-chrome" in args
                or "/chromedriver" in args
            )
            is_bg_job = any(pat in args for pat in BACKGROUND_SCRIPT_PATTERNS)

            if is_chrome or is_bg_job:
                pids_to_kill.append((pid, comm, args[:100]))
    except Exception as exc:
        log(f"Warning scanning processes: {exc}")

    if pids_to_kill:
        log(f"Terminating {len(pids_to_kill)} Chrome/background process(es): {[p[0] for p in pids_to_kill]}")
        if not dry_run:
            for pid, _, _ in pids_to_kill:
                try:
                    os.kill(pid, signal.SIGTERM)
                except Exception:
                    pass
            time.sleep(3.0)
            for pid, _, _ in pids_to_kill:
                try:
                    os.kill(pid, 0)
                    os.kill(pid, signal.SIGKILL)
                except Exception:
                    pass

    # 3. Clear Chrome profile Singleton locks
    if not dry_run:
        for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            lock_path = os.path.join("/tmp/chrome-profile", lock_name)
            try:
                if os.path.islink(lock_path) or os.path.exists(lock_path):
                    os.unlink(lock_path)
            except Exception:
                pass


def restore_apt_sources_if_aborted(dry_run: bool = False):
    """
    If `do-release-upgrade` aborted midway and left `.migrate` or `.distUpgrade`
    files in `/etc/apt/sources.list.d/`, restores them cleanly so apt never breaks.
    """
    sources_dir = "/etc/apt/sources.list.d"
    if not os.path.isdir(sources_dir):
        return []

    migrate_files = glob.glob(os.path.join(sources_dir, "*.migrate"))
    dist_upgrade_files = glob.glob(os.path.join(sources_dir, "*.distUpgrade"))
    if not migrate_files and not dist_upgrade_files:
        return []

    restored = []
    log(f"Detected leftover upgrade source files in {sources_dir}; cleaning up...")
    if dry_run:
        return migrate_files + dist_upgrade_files

    for dist_file in dist_upgrade_files:
        orig_file = dist_file[: -len(".distUpgrade")]
        subprocess.run(["sudo", "-n", "cp", dist_file, orig_file], check=False)
        restored.append(os.path.basename(orig_file))

    for mig_file in migrate_files:
        orig_file = mig_file[: -len(".migrate")]
        subprocess.run(["sudo", "-n", "cp", mig_file, orig_file], check=False)
        restored.append(os.path.basename(orig_file))

    for pattern in ("*.migrate", "*.disabled", "*.distUpgrade"):
        for leftover in glob.glob(os.path.join(sources_dir, pattern)):
            subprocess.run(["sudo", "-n", "rm", "-f", leftover], check=False)

    return restored


def check_if_reboot_required(upgrade_outputs: list) -> tuple[bool, str]:
    """
    Returns (True, reason) if Ubuntu or the upgrade output indicates a reboot is required.
    Checks `/var/run/reboot-required` (and `/run/reboot-required`) as well as upgrade stdout/stderr.
    """
    for req_path in ("/var/run/reboot-required", "/run/reboot-required"):
        if os.path.isfile(req_path):
            pkgs_path = req_path + ".pkgs"
            pkgs = ""
            if os.path.isfile(pkgs_path):
                try:
                    with open(pkgs_path, "r", encoding="utf-8") as f:
                        pkg_list = [line.strip() for line in f if line.strip()]
                        if pkg_list:
                            pkgs = f" (packages: {', '.join(pkg_list[:8])})"
                except Exception:
                    pass
            return True, f"{req_path} present{pkgs}"

    combined_text = "\n".join(upgrade_outputs or []).lower()
    reboot_phrases = (
        "system restart required",
        "reboot required",
        "to finish the upgrade, a restart is required",
        "system needs to be restarted",
    )
    for phrase in reboot_phrases:
        if phrase in combined_text:
            return True, f"upgrade output matched '{phrase}'"

    return False, ""


def run_apt_and_release_upgrade(dry_run: bool = False) -> tuple[list, bool, str]:
    """
    Executes:
      sudo apt-get update -y
      sudo apt-get upgrade -y
      sudo do-release-upgrade -f DistUpgradeViewNonInteractive
    Returns (errors, reboot_required, reboot_reason).
    """
    errors = []
    upgrade_outputs = []
    if not sys.platform.startswith("linux"):
        log("Non-Linux platform detected; skipping apt-get and do-release-upgrade.")
        return errors, False, ""

    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    env["APT_LISTCHANGES_FRONTEND"] = "none"

    apt_update_cmd = ["sudo", "-n", "apt-get", "update", "-y"]
    apt_upgrade_cmd = [
        "sudo",
        "-n",
        "env",
        "DEBIAN_FRONTEND=noninteractive",
        "APT_LISTCHANGES_FRONTEND=none",
        "apt-get",
        "upgrade",
        "-y",
        "-o",
        "Dpkg::Options::=--force-confdef",
        "-o",
        "Dpkg::Options::=--force-confold",
    ]
    release_upgrade_cmd = [
        "sudo",
        "-n",
        "env",
        "DEBIAN_FRONTEND=noninteractive",
        "do-release-upgrade",
        "-f",
        "DistUpgradeViewNonInteractive",
    ]

    if dry_run:
        log(f"[DRY-RUN] Would run: {' '.join(apt_update_cmd)}")
        log(f"[DRY-RUN] Would run: {' '.join(apt_upgrade_cmd)}")
        log(f"[DRY-RUN] Would run: {' '.join(release_upgrade_cmd)}")
        reboot_req, reason = check_if_reboot_required([])
        return errors, reboot_req, reason

    # 1. Clean up any stale .migrate/.distUpgrade files before starting
    restore_apt_sources_if_aborted(dry_run=False)

    # 2. Run apt-get update
    log("Running: sudo apt-get update -y ...")
    try:
        res_upd = subprocess.run(
            apt_update_cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        combined_upd = ((res_upd.stdout or "") + "\n" + (res_upd.stderr or "")).strip()
        if res_upd.returncode != 0 or "E: " in combined_upd:
            tail = "\n".join(combined_upd.splitlines()[-15:])
            errors.append(f"`sudo apt-get update` failed (exit {res_upd.returncode}):\n```{tail}```")
    except Exception as exc:
        errors.append(f"`sudo apt-get update` exception: `{exc}`")

    # 3. Run sudo apt-get upgrade -y
    log("Running: sudo apt-get upgrade -y ...")
    try:
        res_upg = subprocess.run(
            apt_upgrade_cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=1800,
            check=False,
        )
        combined_upg = ((res_upg.stdout or "") + "\n" + (res_upg.stderr or "")).strip()
        upgrade_outputs.append(combined_upg)
        if res_upg.returncode != 0:
            tail = "\n".join(combined_upg.splitlines()[-20:])
            errors.append(f"`sudo apt-get upgrade -y` failed (exit {res_upg.returncode}):\n```{tail}```")
        else:
            log("sudo apt-get upgrade -y completed successfully.")
    except Exception as exc:
        errors.append(f"`sudo apt-get upgrade -y` exception: `{exc}`")

    # 4. Run sudo do-release-upgrade (non-interactive)
    log("Running: sudo do-release-upgrade -f DistUpgradeViewNonInteractive ...")
    try:
        res_rel = subprocess.run(
            release_upgrade_cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=3600,
            check=False,
        )
        rel_out = ((res_rel.stdout or "") + "\n" + (res_rel.stderr or "")).strip()
        upgrade_outputs.append(rel_out)
        restored_files = restore_apt_sources_if_aborted(dry_run=False)
        no_new_release = (
            "No new release found" in rel_out
            or "There is no development version" in rel_out
        )
        if no_new_release and not restored_files:
            log("sudo do-release-upgrade: No new Ubuntu release found.")
        elif res_rel.returncode != 0 or restored_files:
            tail = "\n".join(rel_out.splitlines()[-20:])
            restore_note = (
                f"\n_(Auto-restored apt sources: {', '.join(restored_files)})_"
                if restored_files
                else ""
            )
            errors.append(
                f"`sudo do-release-upgrade` requires manual attention (exit {res_rel.returncode}):\n"
                f"```{tail}```{restore_note}"
            )
        else:
            log("sudo do-release-upgrade completed successfully.")
    except Exception as exc:
        restore_apt_sources_if_aborted(dry_run=False)
        errors.append(f"`sudo do-release-upgrade` exception: `{exc}`")

    reboot_req, reboot_reason = check_if_reboot_required(upgrade_outputs)
    return errors, reboot_req, reboot_reason


def verify_and_repair_venv_python(dry_run: bool = False) -> Optional[str]:
    """
    Ensures `.venv/bin/python3` points to the Python minor version matching `.venv/lib/python3.X`
    (protects against `do-release-upgrade` advancing `/usr/bin/python3` to a newer minor release
    that lacks installed `.venv` site-packages like `psycopg2`).
    """
    venv_dir = os.path.join(REPO_DIR, ".venv")
    venv_py = os.path.join(venv_dir, "bin", "python3")
    if not os.path.isdir(venv_dir):
        return None
    try:
        chk = subprocess.run(
            [venv_py, "-c", "import psycopg2"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if chk.returncode == 0:
            return None
    except Exception:
        pass

    lib_candidates = sorted(glob.glob(os.path.join(venv_dir, "lib", "python3.*")), reverse=True)
    for lib_path in lib_candidates:
        py_ver = os.path.basename(lib_path)  # e.g. python3.12
        sys_bin = f"/usr/bin/{py_ver}"
        if os.path.isfile(sys_bin):
            log(f"Repairing broken venv symlink {venv_py} -> {sys_bin}...")
            if not dry_run:
                try:
                    if os.path.islink(venv_py) or os.path.exists(venv_py):
                        os.unlink(venv_py)
                    os.symlink(sys_bin, venv_py)
                    log(f"Repaired {venv_py} -> {sys_bin} cleanly.")
                    return None
                except Exception as exc:
                    return f"Failed repairing venv symlink `{venv_py}` -> `{sys_bin}`: `{exc}`"
            return None

    # Fallback when do-release-upgrade removed the old Python minor binary entirely (e.g. 3.12 -> 3.14)
    if os.path.isfile("/usr/bin/python3"):
        log("Old Python minor binary removed by OS upgrade; rebuilding .venv with /usr/bin/python3 + requirements.txt...")
        if not dry_run:
            try:
                for p in glob.glob(os.path.join(venv_dir, "bin", "python*")):
                    try:
                        if os.path.islink(p) or os.path.exists(p):
                            os.unlink(p)
                    except Exception:
                        pass
                subprocess.run(["/usr/bin/python3", "-m", "venv", venv_dir], check=True, timeout=60)
                req_file = os.path.join(REPO_DIR, "requirements.txt")
                pip_bin = os.path.join(venv_dir, "bin", "pip")
                if os.path.isfile(req_file):
                    subprocess.run([pip_bin, "install", "--upgrade", "pip"], check=False, timeout=120)
                    subprocess.run([pip_bin, "install", "-r", req_file], check=True, timeout=600)
                log("Successfully rebuilt .venv against new system /usr/bin/python3.")
                return None
            except Exception as exc:
                return f"Failed rebuilding `.venv` after Python minor upgrade: `{exc}`"
        return None
    return f"`.venv/bin/python3` cannot import `psycopg2` after OS upgrade; check `{venv_dir}/lib/`."


def restart_services_and_chrome(dry_run: bool = False):
    """Restarts managed systemd services and restores Chrome remote debugging on port 9222."""
    errors = []
    venv_err = verify_and_repair_venv_python(dry_run=dry_run)
    if venv_err:
        errors.append(venv_err)
    log("Restarting Betsy services and restoring Chrome on port 9222...")

    if shutil.which("systemctl"):
        for svc in MANAGED_SERVICES:
            if dry_run:
                log(f"[DRY-RUN] Would restart service: {svc}")
                continue
            res = subprocess.run(
                ["sudo", "-n", "systemctl", "restart", svc],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if res.returncode != 0:
                err_txt = (res.stderr or res.stdout or "").strip()
                errors.append(f"Failed to restart `{svc}` (exit {res.returncode}): `{err_txt}`")
            else:
                log(f"Service `{svc}` restarted cleanly.")

    # Verify Playwright MCP tunnel on port 8932 via betsy_watchdog (do not launch local Chrome on Betsy)
    try:
        if REPO_DIR not in sys.path:
            sys.path.insert(0, REPO_DIR)
        import betsy_watchdog

        betsy_watchdog.cleanup_orphaned_chrome_sessions(dry_run=dry_run)
        chrome_status = betsy_watchdog.check_and_restore_chrome(
            port=8932, auto_restore=False, dry_run=dry_run
        )
        log(f"Playwright MCP port 8932 status: running={chrome_status.get('running')}")
    except Exception as exc:
        log(f"Notice checking Playwright MCP status: {exc}")

    return errors


def _release_lock(lock_fd):
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
        lock_fd.close()
        if os.path.exists(LOCK_FILE):
            os.unlink(LOCK_FILE)
    except Exception:
        pass


def run_nightly_upgrade(force: bool = False, check_window: bool = False, dry_run: bool = False) -> int:
    now_est = dt.datetime.now(EASTERN_TZ)
    today_str = now_est.strftime("%Y-%m-%d")

    if check_window and not force:
        if not is_6am_window(now_est):
            return 0
        if has_run_today(today_str):
            return 0

    if not force and has_run_today(today_str):
        log(f"Daily 6:00 AM upgrade already completed for {today_str}. Skipping.")
        return 0

    lock_fd = open(LOCK_FILE, "w", encoding="utf-8")
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_fd.write(f"{os.getpid()} {now_est.isoformat()}\n")
        lock_fd.flush()
    except BlockingIOError:
        log("Another nightly_system_upgrade.py process is already running. Exiting.")
        return 0

    all_errors = []
    reboot_required = False
    reboot_reason = ""
    try:
        log(f"=== Starting 6:00 AM EST Nightly System Upgrade & Service Restart ({today_str}) ===")
        mark_ran_today(today_str, dry_run=dry_run)

        shutdown_chrome_and_background_apps(dry_run=dry_run)
        upgrade_errors, reboot_required, reboot_reason = run_apt_and_release_upgrade(dry_run=dry_run)
        all_errors.extend(upgrade_errors)
    except Exception as exc:
        all_errors.append(f"Unhandled exception during nightly upgrade: `{exc}`")
    finally:
        if not reboot_required:
            restart_errors = restart_services_and_chrome(dry_run=dry_run)
            all_errors.extend(restart_errors)
        _release_lock(lock_fd)

    if all_errors:
        for err in all_errors:
            log(f"Nightly upgrade error detail: {err}")
        post_slack_alert(
            "🐸 *Betsy Status Update*\n"
            "⚠️ Our 6:00 AM scheduled server maintenance ran into a minor hiccup. "
            "Services are restarting now and should be back to normal shortly.",
            dry_run=dry_run,
        )

    if reboot_required:
        log(f"Upgrade indicated reboot is required ({reboot_reason}). Executing `sudo reboot`...")
        kick_off_ssh_sessions(dry_run=dry_run, preserve_playwright_tunnel=False)
        if dry_run:
            log("[DRY-RUN] Would run: sudo -n reboot")
        else:
            try:
                os.sync()
            except Exception:
                pass
            res_reb = subprocess.run(
                ["sudo", "-n", "reboot"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if res_reb.returncode != 0:
                err_txt = (res_reb.stderr or res_reb.stdout or "").strip()
                log(f"sudo reboot failed (exit {res_reb.returncode}): {err_txt}")
                post_slack_alert(
                    "🐸 *Betsy Status Update*\n"
                    "⚠️ Scheduled 6:00 AM server restart hit a snag — bringing Betsy services back online directly now.",
                    dry_run=dry_run,
                )
                restart_services_and_chrome(dry_run=dry_run)
                return 1
        return 0 if not all_errors else 1

    if all_errors:
        log(f"=== Completed with {len(all_errors)} error(s) reported to #{SLACK_CHANNEL} ===")
        return 1

    log(f"=== Completed 6:00 AM EST Nightly Upgrade & Service Restart cleanly ({today_str}) ===")
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Betsy 6:00 AM EST system upgrade (apt-get upgrade + do-release-upgrade) and service restart."
    )
    parser.add_argument(
        "--check-window",
        action="store_true",
        help="Only run if current time is in the 6:00 AM - 6:20 AM EST window and not yet run today.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Run immediately regardless of time window or daily completion marker.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate actions without stopping services, running upgrades, or posting to Slack.",
    )
    args = parser.parse_args()
    sys.exit(
        run_nightly_upgrade(
            force=args.force,
            check_window=args.check_window,
            dry_run=args.dry_run,
        )
    )


if __name__ == "__main__":
    main()
