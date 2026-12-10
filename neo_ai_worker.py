#!/usr/bin/env python3
"""
neo_ai_worker.py

Opportunistic Dual-Slot AI Inference Worker for MacBook Neo.
Connects exclusively to Mac Studio's Primary PostgreSQL Publisher via Lightsail
tunnel port 15432 (verifying `pg_publication` contains `'betsy_data_pub'`),
never writing to Lightsail's logical subscriber replica (port 5432).

Runs two concurrent AI slots:
  - Slot A (agy):   drains pending `gpt_oss`, `gemini`, `claude` attempts
  - Slot B (codex): drains pending `openai` attempts
And when Tier 1 (`ModelAnalysisAttempt`) is empty and both slots are idle:
  - Tier 2: backfills unscored upcoming curated player props (`temp.picks`)
  - Tier 3: backfills unscored upcoming linked game picks (`temp.picks`)
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import psycopg2


REPO_DIR = Path(__file__).resolve().parent
DJANGO_DIR = REPO_DIR / "django"
DEFAULT_PRIMARY_PORT = int(os.environ.get("NEO_PRIMARY_DB_PORT", "15432"))
LOCK_PATH = Path("/tmp/betsy_neo_ai_worker.lock")
INFLIGHT_PATH = Path("/tmp/neo_ai_worker_inflight.json")
STATUS_PATH = Path("/tmp/neo_ai_worker_status.json")
PICK_AI_ADVISORY_CLASS_ID = 774100

AGY_PROVIDERS = ("gpt_oss", "gemini", "claude")
AGY_MAIN_PROVIDERS = ("gemini", "gpt_oss")
CODEX_PROVIDERS = ("openai",)

_DJANGO_READY = False
_DJANGO_LOCK = threading.Lock()


class PrimaryDBVerificationError(RuntimeError):
    """Raised when the target database is not the Primary Publisher ('betsy_data_pub') or standalone read-write primary."""


def _load_dotenv_defaults(path: Path) -> None:
    if not path.is_file():
        return
    try:
        for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, val)
    except Exception:
        pass


def setup_environment(primary_port: int = DEFAULT_PRIMARY_PORT) -> str:
    """
    Configures PATH, loads repo dotenv defaults, and forces DB env vars to point
    strictly at the Primary DB tunnel on 127.0.0.1:<primary_port>.
    """
    extra_bins = [
        str(REPO_DIR / ".venv" / "bin"),
        os.path.expanduser("~/.local/bin"),
        os.path.expanduser("~/.gemini/bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    current_path = os.environ.get("PATH", "")
    parts = [p for p in current_path.split(":") if p]
    merged: list[str] = []
    for p in extra_bins + parts:
        if p not in merged:
            merged.append(p)
    os.environ["PATH"] = ":".join(merged)

    _load_dotenv_defaults(REPO_DIR / ".env")
    _load_dotenv_defaults(REPO_DIR / ".env.local")

    dsn = f"dbname='sports' user='postgres' host='127.0.0.1' port='{int(primary_port)}'"
    os.environ["DB_HOST"] = "127.0.0.1"
    os.environ["DB_PORT"] = str(int(primary_port))
    os.environ["PGHOST"] = "127.0.0.1"
    os.environ["PGPORT"] = str(int(primary_port))
    os.environ["SPORTS_DB_DSN"] = dsn
    os.environ["VSIN_CRON_ENABLED"] = "0"
    os.environ["RUN_ALL_CRON"] = "0"
    os.environ["PYTHONUNBUFFERED"] = "1"
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")

    for p in (str(DJANGO_DIR), str(REPO_DIR)):
        if p not in sys.path:
            sys.path.insert(0, p)

    return dsn


def ensure_django_setup() -> None:
    global _DJANGO_READY
    if _DJANGO_READY:
        return
    with _DJANGO_LOCK:
        if _DJANGO_READY:
            return
        import django
        django.setup()
        _DJANGO_READY = True


def is_tcp_port_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def verify_primary_publisher(conn: Any, allow_standalone_primary: bool = False) -> bool:
    """
    Returns True only if the connected PostgreSQL database is a safe primary writer:
    - Default (`allow_standalone_primary=False`): verifies `pg_publication` contains `'betsy_data_pub'`.
    - Standalone Azure VM (`allow_standalone_primary=True`): verifies `NOT pg_is_in_recovery()` and
      no active logical replication subscription (`pg_subscription.subenabled`), preventing replica writes.
    """
    with conn.cursor() as cur:
        if allow_standalone_primary:
            cur.execute(
                """
                SELECT
                    (NOT pg_is_in_recovery())
                    AND NOT EXISTS (
                        SELECT 1 FROM pg_subscription WHERE subenabled = TRUE
                    )
                """
            )
            row = cur.fetchone()
            return bool(row and row[0])
        cur.execute("SELECT EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'betsy_data_pub')")
        row = cur.fetchone()
        return bool(row and row[0])


def open_verified_primary_connection(
    dsn: str,
    connect_fn: Callable[..., Any] = psycopg2.connect,
    connect_timeout: int = 5,
    allow_standalone_primary: bool = False,
) -> Any:
    """
    Opens a psycopg2 connection and refuses to proceed unless the target DB is verified
    as a safe primary writer (either 'betsy_data_pub' publisher or standalone read-write primary).
    """
    conn = connect_fn(dsn, connect_timeout=connect_timeout)
    try:
        conn.autocommit = True
        if not verify_primary_publisher(conn, allow_standalone_primary=allow_standalone_primary):
            msg = (
                "Target database is in recovery or has an active logical subscription (refusing to write to replica)."
                if allow_standalone_primary
                else "Target database does not publish 'betsy_data_pub' (refusing to write to replica)."
            )
            raise PrimaryDBVerificationError(msg)
        return conn
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        raise


class TunnelManager:
    """Self-healing outbound-only local SSH port forward to Betsy's Primary PostgreSQL."""

    def __init__(
        self,
        ssh_host: str = "betsy",
        local_port: int = DEFAULT_PRIMARY_PORT,
        remote_port: int = DEFAULT_PRIMARY_PORT,
        ssh_key: Optional[str] = None,
    ):
        self.ssh_host = ssh_host
        self.local_port = int(local_port)
        self.remote_port = int(remote_port)
        self.ssh_key = (ssh_key or "").strip() or None
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self.last_error: str = ""

    def ensure_tunnel(self, wait_seconds: float = 4.0) -> bool:
        if is_tcp_port_open("127.0.0.1", self.local_port, timeout=1.0):
            self.last_error = ""
            return True

        if self._proc is not None and self._proc.poll() is None:
            # Tunnel process alive, give it a moment to bind
            deadline = time.monotonic() + min(1.5, wait_seconds)
            while time.monotonic() < deadline:
                if is_tcp_port_open("127.0.0.1", self.local_port, timeout=0.5):
                    self.last_error = ""
                    return True
                if self._proc.poll() is not None:
                    break
                time.sleep(0.25)

        if self._proc is not None and self._proc.poll() is not None:
            self._reap_proc()

        if self._proc is None:
            cmd = [
                "ssh",
                "-N",
                "-S", "none",
                "-o", "ControlMaster=no",
                "-o", "ClearAllForwardings=yes",
                "-o", "ExitOnForwardFailure=yes",
                "-o", "BatchMode=yes",
                "-o", "ServerAliveInterval=30",
                "-o", "ServerAliveCountMax=3",
                "-o", "ConnectTimeout=8",
            ]
            if self.ssh_key:
                cmd.extend(["-i", os.path.expanduser(self.ssh_key), "-o", "IdentitiesOnly=yes"])
            cmd.extend([
                "-L", f"127.0.0.1:{self.local_port}:127.0.0.1:{self.remote_port}",
                self.ssh_host,
            ])
            try:
                self._proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
            except Exception as exc:
                self.last_error = f"ssh launch failed: {exc}"
                return False

            deadline = time.monotonic() + wait_seconds
            while time.monotonic() < deadline:
                if is_tcp_port_open("127.0.0.1", self.local_port, timeout=0.5):
                    self.last_error = ""
                    return True
                if self._proc.poll() is not None:
                    self._reap_proc()
                    return False
                time.sleep(0.25)

        if is_tcp_port_open("127.0.0.1", self.local_port, timeout=0.8):
            self.last_error = ""
            return True
        if self._proc is not None and self._proc.poll() is not None:
            self._reap_proc()
        elif not self.last_error:
            self.last_error = f"Port 127.0.0.1:{self.local_port} not accepting connections"
        return False

    def _reap_proc(self) -> None:
        if self._proc is None:
            return
        try:
            _, err = self._proc.communicate(timeout=1.0)
            msg = (err or b"").decode("utf-8", errors="replace").strip()
            if msg:
                self.last_error = msg.splitlines()[-1]
            else:
                self.last_error = f"ssh exited with code {self._proc.returncode}"
        except Exception:
            self.last_error = "ssh tunnel exited"
        self._proc = None

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
        self._proc = None


class InflightTracker:
    """Thread-safe tracker of attempt IDs claimed by this Neo worker for crash/sleep recovery."""

    def __init__(self, path: Path = INFLIGHT_PATH):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read_unlocked(self) -> list[int]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw = raw.get("attempt_ids", [])
            if not isinstance(raw, list):
                return []
            ids: list[int] = []
            for item in raw:
                try:
                    val = int(item)
                    if val not in ids:
                        ids.append(val)
                except (TypeError, ValueError):
                    pass
            return ids
        except Exception:
            return []

    def _write_unlocked(self, ids: list[int]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = {
            "pid": os.getpid(),
            "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "attempt_ids": ids,
        }
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def load_ids(self) -> list[int]:
        with self._lock:
            return self._read_unlocked()

    def add(self, attempt_id: int) -> None:
        aid = int(attempt_id)
        with self._lock:
            ids = self._read_unlocked()
            if aid not in ids:
                ids.append(aid)
                self._write_unlocked(ids)

    def remove(self, attempt_id: int) -> None:
        aid = int(attempt_id)
        with self._lock:
            ids = self._read_unlocked()
            if aid in ids:
                ids = [x for x in ids if x != aid]
                self._write_unlocked(ids)

    def recover_inflight_attempts(self, conn: Any, allow_standalone_primary: bool = False) -> list[int]:
        """
        Resets any stale in-flight attempts recorded in `self.path` that are still
        `status = 'running'` in Primary DB back to `'pending'` so they are immediately re-queued.
        """
        with self._lock:
            ids = self._read_unlocked()
            if not ids:
                return []
            if not verify_primary_publisher(conn, allow_standalone_primary=allow_standalone_primary):
                raise PrimaryDBVerificationError(
                    "Refusing inflight recovery on non-primary database."
                )
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.sports_modelanalysisattempt
                    SET status = 'pending',
                        started_at = NULL
                    WHERE id = ANY(%s)
                      AND status = 'running'
                    RETURNING id
                    """,
                    (ids,),
                )
                reset_rows = cur.fetchall() or []
            reset_ids = [int(r[0]) for r in reset_rows]
            self._write_unlocked([])
            return reset_ids


class StatusStore:
    """Thread-safe atomic writer for `/tmp/neo_ai_worker_status.json`."""

    def __init__(self, path: Path = STATUS_PATH, primary_port: int = DEFAULT_PRIMARY_PORT):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.data: dict[str, Any] = {
            "pid": os.getpid(),
            "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "state": "starting",
            "state_detail": "",
            "primary_db_port": int(primary_port),
            "primary_db_ok": False,
            "slot_a_active": None,
            "slot_b_active": None,
            "backfill_active": None,
            "counts": {
                "tier1_completed": 0,
                "tier1_failed": 0,
                "tier2_props_completed": 0,
                "tier3_picks_completed": 0,
                "recovered_on_boot": 0,
            },
        }

    def update(self, **fields: Any) -> None:
        with self._lock:
            for k, v in fields.items():
                self.data[k] = v
            self.data["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            self._flush_unlocked()

    def increment(self, key: str, amount: int = 1) -> None:
        with self._lock:
            counts = self.data.setdefault("counts", {})
            counts[key] = int(counts.get(key, 0)) + int(amount)
            self.data["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            self._flush_unlocked()

    def _flush_unlocked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass


def fetch_next_pending_attempt(conn: Any, providers: tuple[str, ...]) -> Optional[tuple[int, str, str]]:
    """
    Selects the highest-priority pending ModelAnalysisAttempt for the given provider tuple.
    Orders by upcoming unstarted game urgency, then complementary provider order
    (gpt_oss -> gemini -> claude), then created_at ASC.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT a.id, a.provider, a.snapshot_id::text
            FROM public.sports_modelanalysisattempt a
            JOIN public.sports_gameanalysissnapshot s ON s.id = a.snapshot_id
            LEFT JOIN sports.data d ON d.id = s.sports_data_id
            WHERE a.status = 'pending'
              AND a.provider = ANY(%s)
            ORDER BY
              CASE
                WHEN d.id IS NOT NULL
                     AND COALESCE(d.is_final, FALSE) IS FALSE
                     AND LOWER(COALESCE(d.status, 'upcoming')) NOT IN ('finished', 'final', 'closed')
                     AND d.date >= (NOW() AT TIME ZONE 'America/New_York') - INTERVAL '15 minutes'
                     AND d.date <= (NOW() AT TIME ZONE 'America/New_York') + INTERVAL '6 hours'
                THEN 0
                ELSE 1
              END ASC,
              CASE WHEN d.id IS NOT NULL THEN d.date ELSE NULL END ASC NULLS LAST,
              CASE a.provider
                WHEN 'gpt_oss' THEN 1
                WHEN 'gemini' THEN 2
                WHEN 'claude' THEN 3
                ELSE 4
              END ASC,
              a.created_at ASC
            LIMIT 1
            """,
            (list(providers),),
        )
        row = cur.fetchone()
        if not row:
            return None
        return int(row[0]), str(row[1]), str(row[2])


def count_pending_tier1(conn: Any) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM public.sports_modelanalysisattempt WHERE status = 'pending'")
        row = cur.fetchone()
        return int(row[0]) if row else 0


def fetch_idle_tier2_prop(conn: Any) -> Optional[dict[str, Any]]:
    """
    Selects one unscored upcoming curated player prop in `temp.picks` not currently
    advisory-locked by Mac Studio:
      - Respected VSiN cappers (`is_capper_allowed_for_ai_service_plays`) + specialists (`chao`, `jd`, `user_ai`)
      - Pikkit / DK / Goldmine / Propawinnabaego props (`dk_diff`, `pikkit_fade`) ONLY within <= 35m of game time.
    """
    from service_plays_filter import is_capper_allowed_for_ai_service_plays

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT p.mid, p.sport, p.expert_name, p.pick_text, p.vsingameid,
                   p.sports_data_id, p.prop_source,
                   d.date, d.away_team, d.home_team, d.sport AS g_sport,
                   p.score_openai, p.score_claude
            FROM temp.picks p
            JOIN sports.data d ON d.id = p.sports_data_id
            WHERE p.prop IS TRUE
              AND COALESCE(d.is_final, FALSE) IS FALSE
              AND LOWER(COALESCE(d.status, 'upcoming')) NOT IN ('inprogress', 'live', 'halftime', 'finished', 'final', 'closed')
              AND d.date >= (NOW() AT TIME ZONE 'America/New_York') - INTERVAL '5 minutes'
              AND COALESCE(p.prop_source, 'vsin') IN ('chao', 'jd', 'vsin', 'user_ai')
              AND LOWER(TRIM(COALESCE(p.expert_name, ''))) NOT IN ('dk differential', 'goldmine props', 'propawinnabaego')
              AND d.date <= (NOW() AT TIME ZONE 'America/New_York') + INTERVAL '240 minutes'
              AND (p.score_openai IS NULL OR p.score_claude IS NULL)
              AND NOT EXISTS (
                  SELECT 1 FROM pg_locks
                  WHERE locktype = 'advisory'
                    AND classid = %s
                    AND objid = (p.mid::bigint & 2147483647)::int
              )
            ORDER BY
              CASE COALESCE(p.prop_source, 'vsin')
                WHEN 'chao' THEN 1
                WHEN 'jd' THEN 2
                WHEN 'vsin' THEN 3
                WHEN 'dk_diff' THEN 4
                WHEN 'pikkit_fade' THEN 5
                ELSE 6
              END ASC,
              (COALESCE(p.dk_edge_pct, 0) + GREATEST(COALESCE(p.pk_crowd_delta, 0), 0) * 0.15) DESC,
              d.date ASC
            LIMIT 12
            """,
            (PICK_AI_ADVISORY_CLASS_ID,),
        )
        raw_rows = cur.fetchall() or []
    rows = []
    for r in raw_rows:
        exp = r[2] or ""
        p_src = (r[6] or "vsin").strip().lower()
        sp_val = r[1] or r[10] or ""
        ptxt_val = r[3] or ""
        if p_src == "vsin" and not is_capper_allowed_for_ai_service_plays(
            exp, conn=conn, sport=sp_val, is_prop=True, pick_text=ptxt_val
        ):
            continue
        rows.append(r)
        if len(rows) >= 2:
            break
    if not rows:
        return None
    chosen = rows[1] if len(rows) > 1 else rows[0]
    (
        mid, sp, exp_name, ptxt, vsin_gid,
        sd_id, p_src, g_date, away, home, g_sport,
        sc_oai, sc_cld,
    ) = chosen
    missing: list[str] = []
    if sc_oai is None:
        missing.append("openai")
    if sc_cld is None:
        missing.append("claude")
    if not missing:
        return None
    eff_sport = (sp or g_sport or "NBA").strip().upper()
    date_str = g_date.strftime("%Y-%m-%d") if hasattr(g_date, "strftime") else str(g_date)[:10]
    return {
        "tier": 2,
        "mid": int(mid),
        "sport": eff_sport,
        "expert": exp_name or "DK Differential",
        "pick": ptxt,
        "game_id": vsin_gid or f"{eff_sport}_{sd_id}",
        "sports_data_id": int(sd_id),
        "date": date_str,
        "prop_source": p_src or "vsin",
        "providers": ",".join(missing),
        "matchup": f"{away} @ {home}",
    }


def fetch_idle_tier3_pick(conn: Any, agy_only: bool = False) -> Optional[dict[str, Any]]:
    """
    Selects one unscored upcoming linked non-prop pick in `temp.picks` from a
    respected VSiN capper (or DrChao / JD / user_ai), aged >= 3m so active scrapers
    are not raced, not advisory-locked by primary host.
    """
    from service_plays_filter import is_capper_allowed_for_ai_service_plays

    score_filter_sql = (
        "(p.score_gemini IS NULL OR p.score_gpt_oss IS NULL)"
        if agy_only
        else "(p.score_openai IS NULL OR p.score_gemini IS NULL OR p.score_gpt_oss IS NULL)"
    )

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT p.mid, p.sport, p.expert_name, p.pick_text, p.vsingameid,
                   p.sports_data_id,
                   d.date, d.away_team, d.home_team, d.sport AS g_sport,
                   p.score_openai, p.score_gemini, p.score_gpt_oss
            FROM temp.picks p
            JOIN sports.data d ON d.id = p.sports_data_id
            WHERE p.prop IS NOT TRUE
              AND p.sports_data_id IS NOT NULL
              AND p.created_at < NOW() - INTERVAL '3 minutes'
              AND COALESCE(d.is_final, FALSE) IS FALSE
              AND LOWER(COALESCE(d.status, 'upcoming')) NOT IN ('inprogress', 'live', 'halftime', 'finished', 'final', 'closed')
              AND d.date >= (NOW() AT TIME ZONE 'America/New_York')
              AND d.date <= (NOW() AT TIME ZONE 'America/New_York') + INTERVAL '360 minutes'
              AND {score_filter_sql}
              AND NOT EXISTS (
                  SELECT 1 FROM pg_locks
                  WHERE locktype = 'advisory'
                    AND classid = %s
                    AND objid = (p.mid::bigint & 2147483647)::int
              )
            ORDER BY d.date ASC, p.created_at ASC
            LIMIT 15
            """,
            (PICK_AI_ADVISORY_CLASS_ID,),
        )
        raw_rows = cur.fetchall() or []
    row = None
    for r in raw_rows:
        exp = (r[2] or "").strip()
        sp_val = r[1] or r[9] or ""
        ptxt_val = r[3] or ""
        if exp.lower() in ("drchao", "jonathan davis", "jd") or is_capper_allowed_for_ai_service_plays(
            exp, conn=conn, sport=sp_val, is_prop=False, pick_text=ptxt_val
        ):
            row = r
            break
    if not row:
        return None
    (
        mid, sp, exp_name, ptxt, vsin_gid,
        sd_id, g_date, away, home, g_sport,
        sc_oai, sc_gem, sc_oss,
    ) = row
    missing: list[str] = []
    if not agy_only and sc_oai is None:
        missing.append("openai")
    if sc_gem is None:
        missing.append("gemini")
    if sc_oss is None:
        missing.append("gpt_oss")
    if not missing:
        return None
    eff_sport = (sp or g_sport or "MAJ").strip().upper()
    date_str = g_date.strftime("%Y-%m-%d") if hasattr(g_date, "strftime") else str(g_date)[:10]
    return {
        "tier": 3,
        "mid": int(mid),
        "sport": eff_sport,
        "expert": exp_name or "Unknown Expert",
        "pick": ptxt,
        "game_id": vsin_gid or f"{eff_sport}_{sd_id}",
        "sports_data_id": int(sd_id),
        "date": date_str,
        "providers": ",".join(missing),
        "matchup": f"{away} @ {home}",
    }


def run_pick_backfill_job(job: dict[str, Any], dry_run: bool = False) -> int:
    cmd = [
        sys.executable,
        "-u",
        str(REPO_DIR / "run_pick_pipeline.py"),
        "--pick", str(job["pick"]),
        "--expert", str(job["expert"]),
        "--game-id", str(job["game_id"]),
        "--mid", str(job["mid"]),
        "--sports-data-id", str(job["sports_data_id"]),
        "--date", str(job["date"]),
        "--sport", str(job["sport"]),
        "--providers", str(job["providers"]),
        "--skip-slack",
        "--max-age", "864000",
    ]
    print(
        f"[neo-worker] [Tier {job['tier']}] Backfilling mid={job['mid']} ({job['sport']} {job['matchup']}) "
        f"providers={job['providers']} -> {job['pick']}",
        flush=True,
    )
    if dry_run:
        return 0
    res = subprocess.run(cmd, cwd=str(REPO_DIR), timeout=1800, check=False)
    return int(res.returncode)


def _execute_slot_attempt(
    slot_name: str,
    slot_status_key: str,
    attempt_id: int,
    provider: str,
    snapshot_id: str,
    inflight: InflightTracker,
    status_store: StatusStore,
    stop_event: threading.Event,
    dry_run: bool,
) -> None:
    print(
        f"[neo-worker] [{slot_name}] Picked up attempt id={attempt_id} provider={provider} snapshot={snapshot_id[:8]}",
        flush=True,
    )
    if dry_run:
        return

    ensure_django_setup()
    from django.db import close_old_connections
    from sports.analysis import run_attempt
    from sports.models import ModelAnalysisAttempt

    inflight.add(attempt_id)
    status_store.update(**{
        slot_status_key: {
            "attempt_id": attempt_id,
            "provider": provider,
            "snapshot_id": snapshot_id,
            "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
    })
    completed_cleanly = False
    try:
        close_old_connections()
        run_attempt(attempt_id)
        completed_cleanly = True
        final_status = (
            ModelAnalysisAttempt.objects.filter(pk=attempt_id)
            .values_list("status", flat=True)
            .first()
        )
        if final_status == ModelAnalysisAttempt.STATUS_COMPLETE:
            status_store.increment("tier1_completed", 1)
            print(f"[neo-worker] [{slot_name}] Completed attempt id={attempt_id} ({provider}).", flush=True)
        elif final_status in (ModelAnalysisAttempt.STATUS_FAILED, ModelAnalysisAttempt.STATUS_TIMED_OUT):
            status_store.increment("tier1_failed", 1)
            print(f"[neo-worker] [{slot_name}] Attempt id={attempt_id} ({provider}) ended with status={final_status}.", flush=True)
    except Exception as exc:
        status_store.increment("tier1_failed", 1)
        print(f"[neo-worker] [{slot_name}] Error executing attempt id={attempt_id} ({provider}): {exc}", flush=True)
    finally:
        close_old_connections()
        if completed_cleanly and not stop_event.is_set():
            inflight.remove(attempt_id)
        status_store.update(**{slot_status_key: None})


class NeoAIWorker:
    """Coordinates dual-slot Tier 1 inference and idle Tier 2/3 backfill on Primary Publisher DB."""

    def __init__(
        self,
        dsn: str,
        primary_port: int = DEFAULT_PRIMARY_PORT,
        poll_seconds: float = 2.5,
        enable_props: bool = True,
        enable_picks: bool = True,
        dry_run: bool = False,
        ssh_host: str = "betsy",
        remote_port: Optional[int] = None,
        ssh_key: Optional[str] = None,
        allow_standalone_primary: bool = False,
        agy_only: bool = False,
    ):
        self.dsn = dsn
        self.primary_port = int(primary_port)
        self.remote_port = int(remote_port) if remote_port is not None else (5432 if allow_standalone_primary else self.primary_port)
        self.ssh_host = ssh_host
        self.ssh_key = ssh_key
        self.allow_standalone_primary = bool(allow_standalone_primary)
        self.agy_only = bool(agy_only)
        self.agy_providers = AGY_MAIN_PROVIDERS if self.agy_only else AGY_PROVIDERS
        self.poll_seconds = max(0.5, float(poll_seconds))
        self.enable_props = bool(enable_props) and (not self.agy_only)
        self.enable_picks = bool(enable_picks)
        self.dry_run = bool(dry_run)

        self.tunnel = TunnelManager(
            ssh_host=self.ssh_host,
            local_port=self.primary_port,
            remote_port=self.remote_port,
            ssh_key=self.ssh_key,
        )
        self.inflight = InflightTracker()
        self.status_store = StatusStore(primary_port=self.primary_port)
        self.stop_event = threading.Event()
        self.pause_dispatch_event = threading.Event()

        self._slot_a_thread: Optional[threading.Thread] = None
        self._slot_b_thread: Optional[threading.Thread] = None
        self._recovered_on_boot = False
        self._last_wait_reason: Optional[str] = None

    def _slots_busy(self) -> bool:
        a_alive = self._slot_a_thread is not None and self._slot_a_thread.is_alive()
        b_alive = self._slot_b_thread is not None and self._slot_b_thread.is_alive()
        return a_alive or b_alive

    def _connect_primary(self) -> Optional[Any]:
        if not self.tunnel.ensure_tunnel():
            reason = f"tunnel unavailable ({self.tunnel.last_error or f'port {self.primary_port} closed'})"
            self._log_waiting(reason)
            return None
        try:
            conn = open_verified_primary_connection(
                self.dsn,
                allow_standalone_primary=self.allow_standalone_primary,
            )
        except Exception as exc:
            self._log_waiting(f"primary DB check failed ({exc})")
            return None

        if self._last_wait_reason is not None:
            mode_lbl = "standalone read-write primary" if self.allow_standalone_primary else "betsy_data_pub"
            print(f"[neo-worker] Connected and verified Primary DB on 127.0.0.1:{self.primary_port} ({mode_lbl}).", flush=True)
            self._last_wait_reason = None

        self.status_store.update(primary_db_ok=True, state="running", state_detail="")

        if not self._recovered_on_boot:
            try:
                reset_ids = self.inflight.recover_inflight_attempts(
                    conn,
                    allow_standalone_primary=self.allow_standalone_primary,
                )
                if reset_ids:
                    self.status_store.increment("recovered_on_boot", len(reset_ids))
                    print(f"[neo-worker] Recovered {len(reset_ids)} stale in-flight attempt(s) back to pending: {reset_ids}", flush=True)
            except Exception as rec_exc:
                print(f"[neo-worker] Warning recovering in-flight attempts: {rec_exc}", flush=True)
            self._recovered_on_boot = True

        return conn

    def _log_waiting(self, reason: str) -> None:
        self.status_store.update(
            primary_db_ok=False,
            state="waiting_for_primary_db",
            state_detail=reason,
        )
        if reason != self._last_wait_reason:
            print(f"[neo-worker] Waiting for Primary Publisher DB (127.0.0.1:{self.primary_port}): {reason}", flush=True)
            self._last_wait_reason = reason

    def _maybe_spawn_slot(self, conn: Any, slot_name: str, status_key: str, providers: tuple[str, ...], attr_name: str) -> bool:
        existing: Optional[threading.Thread] = getattr(self, attr_name)
        if existing is not None and existing.is_alive():
            return False
        picked = fetch_next_pending_attempt(conn, providers)
        if not picked:
            return False
        attempt_id, provider, snapshot_id = picked
        if self.dry_run:
            _execute_slot_attempt(
                slot_name, status_key, attempt_id, provider, snapshot_id,
                self.inflight, self.status_store, self.stop_event, dry_run=True,
            )
            return True
        t = threading.Thread(
            target=_execute_slot_attempt,
            args=(slot_name, status_key, attempt_id, provider, snapshot_id, self.inflight, self.status_store, self.stop_event, False),
            daemon=True,
            name=f"neo-{slot_name.lower().replace(' ', '-')}",
        )
        setattr(self, attr_name, t)
        t.start()
        return True

    def run_once(self) -> int:
        """Executes one drain pass (drains Tier 1 if available, otherwise one Tier 2/3 job)."""
        conn = self._connect_primary()
        if conn is None:
            return 1

        try:
            did_tier1 = False
            while not self.stop_event.is_set():
                spawned_a = self._maybe_spawn_slot(conn, "Slot A (agy)", "slot_a_active", self.agy_providers, "_slot_a_thread")
                spawned_b = False if self.agy_only else self._maybe_spawn_slot(conn, "Slot B (codex)", "slot_b_active", CODEX_PROVIDERS, "_slot_b_thread")
                if spawned_a or spawned_b:
                    did_tier1 = True
                if self.dry_run:
                    break
                if not self._slots_busy():
                    break
                self.stop_event.wait(1.0)
                # Refresh connection if idle
                if count_pending_tier1(conn) == 0 and not self._slots_busy():
                    break

            if not did_tier1 and not self._slots_busy() and count_pending_tier1(conn) == 0:
                self._run_idle_backfill_step(conn)
            return 0
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _run_idle_backfill_step(self, conn: Any) -> bool:
        job: Optional[dict[str, Any]] = None
        if self.enable_props:
            job = fetch_idle_tier2_prop(conn)
        if job is None and self.enable_picks:
            job = fetch_idle_tier3_pick(conn, agy_only=self.agy_only)
        if job is None:
            self.status_store.update(state="idle", backfill_active=None)
            return False

        self.status_store.update(
            state="running",
            backfill_active={
                "tier": job["tier"],
                "mid": job["mid"],
                "providers": job["providers"],
                "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            },
        )
        try:
            rc = run_pick_backfill_job(job, dry_run=self.dry_run)
            if rc == 0:
                key = "tier2_props_completed" if job["tier"] == 2 else "tier3_picks_completed"
                self.status_store.increment(key, 1)
        except Exception as exc:
            print(f"[neo-worker] Warning running Tier {job['tier']} backfill mid={job['mid']}: {exc}", flush=True)
        finally:
            self.status_store.update(backfill_active=None)
        return True

    def run_forever(self) -> int:
        print(
            f"[neo-worker] Started opportunistic AI worker PID={os.getpid()} "
            f"(SSH={self.ssh_host} -> 127.0.0.1:{self.remote_port} via local :{self.primary_port}, "
            f"standalone={self.allow_standalone_primary}, agy_only={self.agy_only}, "
            f"providers={self.agy_providers}, poll={self.poll_seconds}s, "
            f"props={self.enable_props}, picks={self.enable_picks})",
            flush=True,
        )
        try:
            while not self.stop_event.is_set():
                conn = self._connect_primary()
                if conn is None:
                    self.stop_event.wait(15.0)
                    continue

                did_backfill = False
                try:
                    self._maybe_spawn_slot(conn, "Slot A (agy)", "slot_a_active", self.agy_providers, "_slot_a_thread")
                    if not self.agy_only:
                        self._maybe_spawn_slot(conn, "Slot B (codex)", "slot_b_active", CODEX_PROVIDERS, "_slot_b_thread")

                    if not self._slots_busy() and count_pending_tier1(conn) == 0:
                        did_backfill = self._run_idle_backfill_step(conn)
                except Exception as loop_exc:
                    print(f"[neo-worker] Loop error: {loop_exc}", flush=True)
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass

                if self.dry_run:
                    self.stop_event.wait(self.poll_seconds)
                elif not did_backfill:
                    self.stop_event.wait(self.poll_seconds)
        finally:
            self._shutdown()
        return 0

    def _shutdown(self) -> None:
        self.stop_event.set()
        for t in (self._slot_a_thread, self._slot_b_thread):
            if t is not None and t.is_alive():
                t.join(timeout=5.0)

        # Reset any attempts still tracked as in-flight on shutdown so primary host picks them up cleanly
        if self.inflight.load_ids():
            try:
                if self.tunnel.ensure_tunnel(wait_seconds=2.0):
                    conn = open_verified_primary_connection(
                        self.dsn,
                        allow_standalone_primary=self.allow_standalone_primary,
                    )
                    try:
                        reset_ids = self.inflight.recover_inflight_attempts(
                            conn,
                            allow_standalone_primary=self.allow_standalone_primary,
                        )
                        if reset_ids:
                            print(f"[neo-worker] Shutdown recovered in-flight attempt(s) to pending: {reset_ids}", flush=True)
                    finally:
                        conn.close()
            except Exception as exc:
                print(f"[neo-worker] Warning resetting in-flight attempts on shutdown: {exc}", flush=True)

        self.status_store.update(
            state="stopped",
            slot_a_active=None,
            slot_b_active=None,
            backfill_active=None,
        )
        self.tunnel.stop()


def _is_pid_running(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def print_status(primary_port: int = DEFAULT_PRIMARY_PORT, allow_standalone_primary: bool = False) -> int:
    tunnel_up = is_tcp_port_open("127.0.0.1", primary_port, timeout=1.0)
    replica_up = is_tcp_port_open("127.0.0.1", 5432, timeout=1.0)

    status_data: dict[str, Any] = {}
    if STATUS_PATH.is_file():
        try:
            status_data = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
        except Exception:
            status_data = {}

    lock_pid: Optional[int] = None
    if LOCK_PATH.is_file():
        try:
            lock_pid = int(LOCK_PATH.read_text(encoding="utf-8").strip() or "0") or None
        except Exception:
            lock_pid = None

    pid = lock_pid or status_data.get("pid")
    alive = _is_pid_running(int(pid)) if pid else False

    print("=== Betsy Remote AI Worker Status ===")
    print(f"Daemon Process: {'RUNNING (PID ' + str(pid) + ')' if alive else 'NOT RUNNING'}")
    if status_data:
        print(f"Worker State:   {status_data.get('state', 'unknown')} ({status_data.get('state_detail') or 'ok'})")
        print(f"Last Updated:   {status_data.get('updated_at', 'n/a')}")
        print(f"Slot A (agy):   {status_data.get('slot_a_active') or 'idle'}")
        print(f"Slot B (codex): {status_data.get('slot_b_active') or 'idle'}")
        print(f"Idle Backfill:  {status_data.get('backfill_active') or 'idle'}")
        print(f"Counters:       {status_data.get('counts') or {}}")

    print(f"Tunnel {primary_port}:   {'LISTENING' if tunnel_up else 'DOWN'}")
    primary_dsn = f"dbname='sports' user='postgres' host='127.0.0.1' port='{int(primary_port)}'"

    conn = None
    source_label = ""
    if tunnel_up:
        try:
            conn = open_verified_primary_connection(
                primary_dsn,
                connect_timeout=3,
                allow_standalone_primary=allow_standalone_primary,
            )
            mode_lbl = "standalone read-write primary verified" if allow_standalone_primary else "betsy_data_pub verified"
            source_label = f"Primary DB (127.0.0.1:{primary_port}, {mode_lbl})"
        except Exception as exc:
            print(f"Primary DB:     ERROR ({exc})")

    if conn is None and replica_up and not allow_standalone_primary:
        try:
            conn = psycopg2.connect("dbname='sports' user='postgres' host='127.0.0.1' port='5432'", connect_timeout=3)
            conn.autocommit = True
            source_label = "Lightsail Replica 127.0.0.1:5432 (replica view - read-only)"
        except Exception:
            conn = None

    if conn is not None:
        try:
            print(f"Queue Source:   {source_label}")
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT provider, status, count(*)
                    FROM public.sports_modelanalysisattempt
                    WHERE status IN ('pending', 'running')
                    GROUP BY 1, 2
                    ORDER BY 1, 2
                    """
                )
                t1_rows = cur.fetchall() or []
            t1_str = ", ".join(f"{p}/{s}={c}" for p, s, c in t1_rows) if t1_rows else "none"
            print(f"Tier 1 Active:  {t1_str}")
            t2 = fetch_idle_tier2_prop(conn)
            t3 = fetch_idle_tier3_pick(conn)
            t2_desc = f"mid={t2['mid']} ({t2['providers']})" if t2 else "none"
            t3_desc = f"mid={t3['mid']} ({t3['providers']})" if t3 else "none"
            print(f"Tier 2 Next:    {t2_desc}")
            print(f"Tier 3 Next:    {t3_desc}")
        except Exception as q_exc:
            print(f"Queue Query:    failed ({q_exc})")
        finally:
            conn.close()
    elif not tunnel_up:
        print(f"Primary DB:     UNAVAILABLE (waiting for SSH tunnel on 127.0.0.1:{primary_port})")

    return 0


def acquire_worker_lock(lock_path: Path = LOCK_PATH) -> Any:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = open(lock_path, "a+", encoding="utf-8")
    try:
        fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fd.close()
        return None
    fd.seek(0)
    fd.truncate()
    fd.write(str(os.getpid()))
    fd.flush()
    return fd


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Opportunistic Remote AI Inference Worker (Mac Mini / MacBook Neo).")
    parser.add_argument("--status", action="store_true", help="Show tunnel, Primary DB, daemon, and queue status.")
    parser.add_argument("--once", action="store_true", help="Run one drain pass and exit.")
    parser.add_argument("--dry-run", action="store_true", help="Log candidate jobs without executing models.")
    parser.add_argument("--no-props", action="store_true", help="Disable Tier 2 idle player-prop backfill.")
    parser.add_argument("--no-picks", action="store_true", help="Disable Tier 3 idle game-pick backfill.")
    parser.add_argument("--poll-seconds", type=float, default=2.5, help="Polling interval in seconds (default: 2.5).")
    parser.add_argument("--primary-port", type=int, default=DEFAULT_PRIMARY_PORT, help="Local tunnel port for Primary DB (default: 15432).")
    parser.add_argument("--remote-port", type=int, default=None, help="Remote PostgreSQL port on SSH host (default: 5432 in --standalone-primary mode, else --primary-port).")
    parser.add_argument("--ssh-host", type=str, default=os.environ.get("BETSY_WORKER_SSH_HOST", "betsy"), help="SSH target host/alias (default: $BETSY_WORKER_SSH_HOST or 'betsy').")
    parser.add_argument("--ssh-key", type=str, default=os.environ.get("BETSY_WORKER_SSH_KEY", ""), help="Optional dedicated SSH private key path for the tunnel.")
    parser.add_argument("--standalone-primary", action="store_true", default=os.environ.get("BETSY_WORKER_STANDALONE_PRIMARY", "").strip().lower() in ("1", "true", "yes"), help="Connect to standalone Azure VM read-write primary Postgres (:5432) without requiring betsy_data_pub.")
    parser.add_argument("--agy-only", action="store_true", default=os.environ.get("BETSY_WORKER_AGY_ONLY", "").strip().lower() in ("1", "true", "yes"), help="Run ONLY agy providers (gemini, gpt_oss) and disable Codex slot.")
    args = parser.parse_args(argv)

    dsn = setup_environment(primary_port=args.primary_port)

    if args.status:
        return print_status(
            primary_port=args.primary_port,
            allow_standalone_primary=args.standalone_primary,
        )

    lock_fd = acquire_worker_lock()
    if lock_fd is None:
        print("[neo-worker] Another neo_ai_worker.py instance is already running; exiting.", flush=True)
        return 0

    worker = NeoAIWorker(
        dsn=dsn,
        primary_port=args.primary_port,
        poll_seconds=args.poll_seconds,
        enable_props=not args.no_props,
        enable_picks=not args.no_picks,
        dry_run=args.dry_run,
        ssh_host=args.ssh_host,
        remote_port=args.remote_port,
        ssh_key=args.ssh_key or None,
        allow_standalone_primary=args.standalone_primary,
        agy_only=args.agy_only,
    )

    def _handle_signal(signum: int, _frame: Any) -> None:
        print(f"[neo-worker] Received signal {signum}; shutting down cleanly...", flush=True)
        worker.stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    try:
        if args.once:
            return worker.run_once()
        return worker.run_forever()
    finally:
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
            lock_fd.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
