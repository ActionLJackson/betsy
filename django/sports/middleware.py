from collections import OrderedDict, deque
from datetime import datetime, timedelta
import hashlib
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time
import urllib.parse

from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.core import signing
from django.db import connection
from django.dispatch import receiver
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.utils import timezone
from .models import UserProfile

security_log = logging.getLogger("sports.security")

RESERVED_ADMIN_USERNAMES = frozenset({
    "joe",
    "admin",
    "administrator",
    "root",
    "superuser",
    "staff",
    "sysadmin",
    "betsy",
    "support",
    "system",
    "moderator",
})

CLIENT_ID_COOKIE_NAME = "betsy_cid"
CLIENT_ID_COOKIE_SALT = "betsy.login.guard.cid.v1"
CLIENT_ID_COOKIE_MAX_AGE = 60 * 60 * 24 * 30  # 30 days
GUARD_FAILURE_DECAY_WINDOW = timedelta(minutes=15)
GUARD_PROTECTED_PATHS = frozenset({
    "/accounts/login/",
    "/admin/login/",
    "/forgot-password/",
    "/accounts/forgot-password/",
    "/betsy/forgot-password/",
    "/reset-password/",
    "/accounts/reset-password/",
    "/betsy/reset-password/",
    "/signup/",
    "/accounts/signup/",
    "/betsy/signup/",
    "/accounts/password_reset/",
})

# Quick lockout tiers (5m initial lockout for fast protection & quick legitimate recovery,
# escalating per-client/per-IP only if an attacker keeps hammering while locked out):
INTELLIGENT_BAN_TIERS = (
    (25, timedelta(hours=4), 4),
    (15, timedelta(minutes=60), 3),
    (9, timedelta(minutes=15), 2),
    (5, timedelta(minutes=5), 1),
)

# ---------------------------------------------------------------------------
# Early-Stage Zero-DB Edge DDoS & Burst Flood Shield Configuration
# ---------------------------------------------------------------------------
DDOS_QUICK_LOCKOUT_SECONDS = int(os.environ.get("BETSY_QUICK_LOCKOUT_SECONDS", "300"))      # 5 min default quick lockout
DDOS_SHORT_COOLDOWN_SECONDS = int(os.environ.get("BETSY_SHORT_COOLDOWN_SECONDS", "180"))    # 3 min burst cooldown
DDOS_AUTH_USER_COOLDOWN_SECONDS = int(os.environ.get("BETSY_USER_COOLDOWN_SECONDS", "120")) # 2 min signed-in burst cooldown

DDOS_AUTH_POST_BURST_15S = int(os.environ.get("BETSY_DDOS_AUTH_BURST_15S", "5"))
DDOS_AUTH_POST_SUSTAINED_60S = int(os.environ.get("BETSY_DDOS_AUTH_SUSTAINED_60S", "10"))
DDOS_DISTRIBUTED_USER_POST_30S = int(os.environ.get("BETSY_DDOS_USER_FLOOD_30S", "12"))

DDOS_ANON_BURST_10S = int(os.environ.get("BETSY_DDOS_ANON_BURST_10S", "30"))
DDOS_ANON_SUSTAINED_60S = int(os.environ.get("BETSY_DDOS_ANON_SUSTAINED_60S", "90"))

DDOS_AUTH_USER_BURST_10S = int(os.environ.get("BETSY_DDOS_USER_BURST_10S", "80"))
DDOS_AUTH_USER_SUSTAINED_60S = int(os.environ.get("BETSY_DDOS_USER_SUSTAINED_60S", "240"))

DDOS_HEAVY_ENDPOINT_60S = int(os.environ.get("BETSY_DDOS_HEAVY_60S", "15"))
DDOS_HEAVY_ANON_POST_60S = int(os.environ.get("BETSY_DDOS_HEAVY_ANON_POST_60S", "2"))

DDOS_SURGE_ANON_10S_THRESHOLD = int(os.environ.get("BETSY_DDOS_SURGE_ANON_10S", "500"))
DDOS_SURGE_DURATION_SECONDS = int(os.environ.get("BETSY_DDOS_SURGE_DURATION_S", "60"))
DDOS_SURGE_COOKIELESS_BURST_10S = int(os.environ.get("BETSY_DDOS_SURGE_BURST_10S", "6"))

DDOS_MAX_BODY_BYTES = int(os.environ.get("BETSY_MAX_BODY_BYTES", str(2 * 1024 * 1024)))
DDOS_MAX_AUTH_BODY_BYTES = int(os.environ.get("BETSY_MAX_AUTH_BODY_BYTES", "32768"))
DDOS_MAX_TRACKED_KEYS = 10000

SCANNER_TRAP_PREFIXES = (
    "/.env",
    "/.git",
    "/.aws",
    "/wp-admin",
    "/wp-login.php",
    "/wp-includes",
    "/xmlrpc.php",
    "/phpmyadmin",
    "/pma/",
    "/vendor/phpunit",
    "/cgi-bin/",
    "/boaform/",
    "/actuator/",
    "/HNAP1",
)

HEAVY_COMPUTE_PATH_TOKENS = (
    "/run-model/",
    "/run-live-in-play/",
    "/ai-grade-good-candidates/",
    "/continue-conversation/",
    "/gemini-chat/",
    "/regenerate-summary/",
    "/refresh-data/",
    "/vsin/refresh/",
    "/scores/refresh/",
    "/props/sync-dk/",
    "/similar-games/",
    "/search-matching-data/",
    "/pattern-compare/",
    "/ask-antigravity/",
)

BOT_PLAIN_UA_TOKENS = (
    "curl/",
    "python-requests",
    "python-urllib",
    "httpx/",
    "aiohttp/",
    "go-http-client",
    "scrapy",
    "wget/",
    "libwww-perl",
    "masscan",
    "nmap",
    "zgrab",
    "nuclei",
    "nikto",
    "sqlmap",
)

_GUARD_TABLE_READY = False
_GUARD_TABLE_LOCK = threading.Lock()

# Process-local O(1) DDoS & Quick-Lockout structures (zero database queries)
_DDOS_LOCK = threading.Lock()
_DDOS_IP_WINDOWS: "OrderedDict[str, deque]" = OrderedDict()
_DDOS_AUTH_POST_WINDOWS: "OrderedDict[str, deque]" = OrderedDict()
_DDOS_HEAVY_WINDOWS: "OrderedDict[str, deque]" = OrderedDict()
_DDOS_TARGET_USER_WINDOWS: "OrderedDict[str, deque]" = OrderedDict()
_DDOS_ACTIVE_BANS: "OrderedDict[str, dict]" = OrderedDict()  # key -> {"until": float, "strikes": int, "reason": str, "logged": bool}
_DDOS_GLOBAL_ANON_10S: deque = deque()
_DDOS_SURGE_UNTIL: float = 0.0
_DDOS_BLOCKED_TOTAL: int = 0

_SHARED_BAN_FILE = (
    Path("/dev/shm/betsy_ddos_bans.json")
    if os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK)
    else Path(tempfile.gettempdir()) / "betsy_ddos_bans.json"
)
_SHARED_BAN_LAST_SYNC: float = 0.0
_SHARED_BAN_LAST_MTIME: float = 0.0


def normalize_auth_path(path: str) -> str:
    stripped = (path or "").strip()
    if not stripped or stripped == "/":
        return "/"
    core = stripped.strip("/").lower()
    return f"/{core}/" if core else "/"


def is_auth_protected_path(path: str) -> bool:
    return normalize_auth_path(path) in GUARD_PROTECTED_PATHS


def is_heavy_compute_path(path: str, method: str = "GET") -> bool:
    low = (path or "").lower()
    if any(tok in low for tok in HEAVY_COMPUTE_PATH_TOKENS):
        return True
    if method == "POST" and low.endswith("/run/") and "/api/" in low:
        return True
    return False


def is_scanner_trap_path(path: str) -> bool:
    low = (path or "").lower()
    return any(low.startswith(prefix.lower()) for prefix in SCANNER_TRAP_PREFIXES)


def is_reserved_username(username: str) -> bool:
    """Returns True if a username is reserved/prohibited from public self-registration."""
    norm = (username or "").strip().lower()
    if not norm:
        return False
    if norm in RESERVED_ADMIN_USERNAMES:
        return True
    if norm.startswith(("jadm_", "sadm_", "admin_", "superadmin")):
        return True
    return False


def get_axes_client_ip(request):
    """
    Resolve real client IP address behind Cloudflare Tunnel / reverse proxies.
    Checks HTTP_CF_CONNECTING_IP first (set authoritatively by Cloudflare edge),
    then HTTP_TRUE_CLIENT_IP, HTTP_X_FORWARDED_FOR, and REMOTE_ADDR.
    """
    if request is None or not hasattr(request, "META"):
        return None
    cf_ip = (request.META.get("HTTP_CF_CONNECTING_IP") or "").strip()
    if cf_ip:
        return cf_ip.split(",")[0].strip()
    true_ip = (request.META.get("HTTP_TRUE_CLIENT_IP") or "").strip()
    if true_ip:
        return true_ip.split(",")[0].strip()
    xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return (request.META.get("REMOTE_ADDR") or "").strip() or None


def normalize_client_ip_bucket(ip_str: str | None) -> str | None:
    """
    Normalizes an IP address into a canonical rate-limit bucket:
      - IPv4 -> 'ip4:a.b.c.d'
      - IPv6 -> 'ip6:xxxx:xxxx:xxxx:xxxx::/64' (defeats IPv6 /64 address-rotation floods)
    """
    raw = (ip_str or "").strip()
    if not raw:
        return None
    # Strip optional :port on IPv4 literals
    if raw.count(":") == 1 and "." in raw:
        raw = raw.split(":", 1)[0]
    try:
        addr = ipaddress.ip_address(raw)
        if isinstance(addr, ipaddress.IPv6Address):
            if addr.ipv4_mapped:
                return f"ip4:{addr.ipv4_mapped}"
            net64 = ipaddress.IPv6Network((addr, 64), strict=False)
            return f"ip6:{net64.network_address}/64"
        return f"ip4:{addr}"
    except ValueError:
        return f"ipraw:{raw[:64]}"


def is_trusted_internal_loopback(request) -> bool:
    """
    Returns True ONLY for genuine local loopback requests (e.g. betsy_web_watchdog.py,
    betsy_watchdog.py, Mac Studio reverse-tunnel ops node, or Django test client without
    proxy headers). Requests arriving through cloudflared carry HTTP_CF_CONNECTING_IP
    and/or HTTP_X_FORWARDED_FOR and are NOT exempt.
    """
    if request is None or not hasattr(request, "META"):
        return False
    if (request.META.get("HTTP_CF_CONNECTING_IP") or "").strip():
        return False
    if (request.META.get("HTTP_TRUE_CLIENT_IP") or "").strip():
        return False
    if (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip():
        return False
    remote = (request.META.get("REMOTE_ADDR") or "").strip().lower()
    return remote in {"127.0.0.1", "::1", "localhost", ""}


def _lru_touch_window(store: "OrderedDict[str, deque]", key: str, now_ts: float, max_window_s: float) -> deque:
    dq = store.get(key)
    if dq is not None:
        store.move_to_end(key)
    else:
        if len(store) >= DDOS_MAX_TRACKED_KEYS:
            store.popitem(last=False)
        dq = deque()
        store[key] = dq
    cutoff = now_ts - max_window_s
    while dq and dq[0] <= cutoff:
        dq.popleft()
    return dq


def _count_since(dq: deque, cutoff: float) -> int:
    if not dq:
        return 0
    # Fast count from right since timestamps are monotonic
    cnt = 0
    for ts in reversed(dq):
        if ts > cutoff:
            cnt += 1
        else:
            break
    return cnt


def _sync_shared_bans_locked(now_ts: float, force_write: bool = False) -> None:
    """
    Synchronizes active DDoS IP/client bans across multi-worker Gunicorn processes via
    an atomic tmpfs JSON file (/dev/shm/betsy_ddos_bans.json) with zero DB queries.
    """
    global _SHARED_BAN_LAST_SYNC, _SHARED_BAN_LAST_MTIME
    if not force_write and (now_ts - _SHARED_BAN_LAST_SYNC) < 1.0:
        return
    _SHARED_BAN_LAST_SYNC = now_ts

    # Purge expired local bans
    expired = [k for k, v in _DDOS_ACTIVE_BANS.items() if v.get("until", 0) <= now_ts]
    for k in expired:
        _DDOS_ACTIVE_BANS.pop(k, None)

    try:
        if _SHARED_BAN_FILE.exists():
            st_mtime = _SHARED_BAN_FILE.stat().st_mtime
            if force_write or st_mtime > _SHARED_BAN_LAST_MTIME:
                raw = _SHARED_BAN_FILE.read_text(encoding="utf-8")
                shared = json.loads(raw) if raw else {}
                if isinstance(shared, dict):
                    for k, entry in shared.items():
                        if not isinstance(entry, dict):
                            continue
                        until = float(entry.get("until") or 0)
                        if until > now_ts:
                            cur = _DDOS_ACTIVE_BANS.get(k)
                            if cur is None or until > cur.get("until", 0):
                                if len(_DDOS_ACTIVE_BANS) >= DDOS_MAX_TRACKED_KEYS:
                                    _DDOS_ACTIVE_BANS.popitem(last=False)
                                _DDOS_ACTIVE_BANS[k] = {
                                    "until": until,
                                    "strikes": max(int(entry.get("strikes") or 1), int((cur or {}).get("strikes") or 0)),
                                    "reason": str(entry.get("reason") or "ddos_rate_limit")[:64],
                                    "logged": True,
                                }
                _SHARED_BAN_LAST_MTIME = st_mtime
    except Exception:
        pass

    if force_write:
        try:
            serializable = {
                k: {
                    "until": round(v["until"], 2),
                    "strikes": v.get("strikes", 1),
                    "reason": v.get("reason", "ddos_rate_limit"),
                }
                for k, v in list(_DDOS_ACTIVE_BANS.items())[-2000:]
                if v.get("until", 0) > now_ts
            }
            tmp_path = _SHARED_BAN_FILE.with_suffix(f".tmp.{os.getpid()}")
            tmp_path.write_text(json.dumps(serializable), encoding="utf-8")
            os.replace(tmp_path, _SHARED_BAN_FILE)
            _SHARED_BAN_LAST_MTIME = _SHARED_BAN_FILE.stat().st_mtime
        except Exception:
            pass


def _activate_ddos_ban_locked(key: str, now_ts: float, base_seconds: int, reason: str) -> tuple[int, int]:
    """
    Sets or escalates an in-memory + cross-worker DDoS lockout on `key`.
    Initial lockout uses the configured quick lockout duration (e.g., 3-5 minutes),
    escalating smoothly if an attacking IP keeps flooding while banned.
    Returns (retry_after_seconds, strikes).
    """
    existing = _DDOS_ACTIVE_BANS.get(key)
    strikes = int(existing.get("strikes", 0)) + 1 if existing else 1
    if strikes <= 1:
        dur = base_seconds
    elif strikes == 2:
        dur = min(1800, base_seconds * 2)
    elif strikes == 3:
        dur = min(3600, base_seconds * 4)
    else:
        dur = min(7200, base_seconds * 8)

    candidate_until = now_ts + max(30, int(dur))
    prev_until = float(existing.get("until", 0)) if existing else 0.0
    final_until = max(prev_until, candidate_until)

    if key in _DDOS_ACTIVE_BANS:
        _DDOS_ACTIVE_BANS.move_to_end(key)
    elif len(_DDOS_ACTIVE_BANS) >= DDOS_MAX_TRACKED_KEYS:
        _DDOS_ACTIVE_BANS.popitem(last=False)

    already_logged = bool(existing and existing.get("logged") and prev_until > now_ts)
    _DDOS_ACTIVE_BANS[key] = {
        "until": final_until,
        "strikes": strikes,
        "reason": reason[:64],
        "logged": True,
    }
    _sync_shared_bans_locked(now_ts, force_write=True)

    retry_after = max(1, int(final_until - now_ts))
    if not already_logged:
        security_log.warning(
            "[DDOS-SHIELD] Quick lockout activated key=%s reason=%s strikes=%s retry_s=%s",
            key,
            reason,
            strikes,
            retry_after,
        )
        print(
            f"[DDOS-SHIELD] Quick lockout activated key={key} reason={reason} strikes={strikes} retry={retry_after}s",
            flush=True,
        )
    return retry_after, strikes


def clear_ddos_username_throttle(username: str) -> None:
    norm = (username or "").strip().lower()
    if not norm:
        return
    with _DDOS_LOCK:
        _DDOS_TARGET_USER_WINDOWS.pop(norm, None)


def clear_ddos_ban_for_ip(ip_str: str | None) -> bool:
    bucket = normalize_client_ip_bucket(ip_str)
    if not bucket:
        return False
    now_ts = time.time()
    with _DDOS_LOCK:
        removed = _DDOS_ACTIVE_BANS.pop(bucket, None) is not None
        _DDOS_IP_WINDOWS.pop(bucket, None)
        _DDOS_AUTH_POST_WINDOWS.pop(bucket, None)
        _DDOS_HEAVY_WINDOWS.pop(bucket, None)
        if removed:
            _sync_shared_bans_locked(now_ts, force_write=True)
        return removed


def reset_ddos_shield_state(clear_shared_file: bool = True, keep_ip_buckets: set[str] | None = None) -> int:
    """Clears active in-memory (and optional shared tmpfs) DDoS bans & sliding windows."""
    global _DDOS_SURGE_UNTIL
    now_ts = time.time()
    with _DDOS_LOCK:
        cleared_cnt = len(_DDOS_ACTIVE_BANS)
        _DDOS_ACTIVE_BANS.clear()
        _DDOS_IP_WINDOWS.clear()
        _DDOS_AUTH_POST_WINDOWS.clear()
        _DDOS_HEAVY_WINDOWS.clear()
        _DDOS_TARGET_USER_WINDOWS.clear()
        _DDOS_GLOBAL_ANON_10S.clear()
        _DDOS_SURGE_UNTIL = 0.0
        if clear_shared_file:
            try:
                _SHARED_BAN_FILE.unlink(missing_ok=True)
            except Exception:
                _sync_shared_bans_locked(now_ts, force_write=True)
    return cleared_cnt


def get_ddos_shield_snapshot() -> dict:
    """Returns live telemetry for the /betsy/ops/ security console."""
    now_ts = time.time()
    with _DDOS_LOCK:
        _sync_shared_bans_locked(now_ts, force_write=False)
        cutoff_10s = now_ts - 10.0
        while _DDOS_GLOBAL_ANON_10S and _DDOS_GLOBAL_ANON_10S[0] <= cutoff_10s:
            _DDOS_GLOBAL_ANON_10S.popleft()

        active_bans = []
        for k, v in reversed(list(_DDOS_ACTIVE_BANS.items())):
            rem = int(v.get("until", 0) - now_ts)
            if rem > 0:
                active_bans.append({
                    "key": k,
                    "remaining_s": rem,
                    "strikes": v.get("strikes", 1),
                    "reason": v.get("reason", "ddos_rate_limit"),
                })
        return {
            "active_ban_count": len(active_bans),
            "active_bans": active_bans[:25],
            "tracked_ips": len(_DDOS_IP_WINDOWS),
            "anon_req_10s": len(_DDOS_GLOBAL_ANON_10S),
            "surge_active": _DDOS_SURGE_UNTIL > now_ts,
            "surge_remaining_s": max(0, int(_DDOS_SURGE_UNTIL - now_ts)),
            "blocked_total": _DDOS_BLOCKED_TOTAL,
            "quick_lockout_s": DDOS_QUICK_LOCKOUT_SECONDS,
        }


def _ensure_login_guard_table(force: bool = False) -> bool:
    """Idempotently creates the login guard table in PostgreSQL or SQLite."""
    global _GUARD_TABLE_READY
    if _GUARD_TABLE_READY and not force:
        return True
    with _GUARD_TABLE_LOCK:
        if _GUARD_TABLE_READY and not force:
            return True
        try:
            with connection.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sports_login_guard (
                        guard_key VARCHAR(128) PRIMARY KEY,
                        key_type VARCHAR(24) NOT NULL,
                        failure_score INTEGER NOT NULL DEFAULT 0,
                        failure_count INTEGER NOT NULL DEFAULT 0,
                        distinct_usernames TEXT NOT NULL DEFAULT '',
                        first_failure_at TIMESTAMP NOT NULL,
                        last_failure_at TIMESTAMP NOT NULL,
                        banned_until TIMESTAMP NULL,
                        ban_tier INTEGER NOT NULL DEFAULT 0,
                        last_path VARCHAR(128) NOT NULL DEFAULT ''
                    )
                    """
                )
            _GUARD_TABLE_READY = True
            return True
        except Exception as exc:
            _GUARD_TABLE_READY = False
            security_log.warning("[SECURITY-GUARD] Could not initialize sports_login_guard: %s", exc)
            return False


def _now_naive_utc() -> datetime:
    """Returns naive UTC datetime consistent across USE_TZ=False PostgreSQL and SQLite."""
    return datetime.utcnow()


def _resolve_ban_tier(failure_score: int):
    for threshold, duration, tier in INTELLIGENT_BAN_TIERS:
        if failure_score >= threshold:
            return duration, tier
    return None, 0


def _compute_client_fingerprint(request) -> str:
    """
    Computes a composite browser/client header fingerprint used when a POST
    arrives without a valid signed `betsy_cid` cookie (e.g., curl/scripts/cookie-stripping bots).
    """
    parts = [
        (request.META.get("HTTP_USER_AGENT") or "").strip(),
        (request.META.get("HTTP_ACCEPT_LANGUAGE") or "").strip(),
        (request.META.get("HTTP_SEC_CH_UA") or "").strip(),
        (request.META.get("HTTP_SEC_CH_UA_PLATFORM") or "").strip(),
        (request.META.get("HTTP_SEC_CH_UA_MOBILE") or "").strip(),
        (request.META.get("HTTP_ACCEPT_ENCODING") or "").strip(),
    ]
    raw = "|".join(parts)
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:32]


def _extract_signed_client_id(request):
    raw_cookie = request.COOKIES.get(CLIENT_ID_COOKIE_NAME)
    if not raw_cookie:
        return None
    signer = signing.Signer(salt=CLIENT_ID_COOKIE_SALT)
    try:
        token = signer.unsign(raw_cookie)
        if token and 16 <= len(token) <= 64:
            return token
    except signing.BadSignature:
        return None
    return None


def _resolve_guard_identity(request):
    """
    Returns (guard_key, key_type, client_token_to_set_or_None).
    Uses cryptographically signed browser token cookie when present,
    falling back to composite header fingerprint when cookies are stripped/absent.
    """
    existing_token = _extract_signed_client_id(request)
    if existing_token:
        key_hash = hashlib.sha256(existing_token.encode("utf-8")).hexdigest()[:32]
        return f"cid:{key_hash}", "signed_cookie", None
    fp = _compute_client_fingerprint(request)
    new_token = secrets.token_urlsafe(24)
    return f"fp:{fp}", "cookieless_fp", new_token


def _resolve_ip_guard_key(request) -> str | None:
    """Returns a guard_key for the client's normalized IPv4 or IPv6 /64 bucket (if external)."""
    if is_trusted_internal_loopback(request):
        return None
    bucket = normalize_client_ip_bucket(get_axes_client_ip(request))
    return f"ip:{bucket}" if bucket else None


def _render_lockout_response(
    request,
    retry_after_seconds: int = DDOS_QUICK_LOCKOUT_SECONDS,
    reason: str = "Too many failed login attempts",
    compact_for_bots: bool = True,
):
    retry_after = max(30, int(retry_after_seconds or DDOS_QUICK_LOCKOUT_SECONDS))
    mins = max(1, (retry_after + 59) // 60)
    if mins >= 120:
        wait_label = f"{mins // 60} hour(s)"
    else:
        wait_label = f"{mins} minute(s)"

    accept = (request.META.get("HTTP_ACCEPT") or "").lower()
    ua_low = (request.META.get("HTTP_USER_AGENT") or "").lower()

    if ("application/json" in accept and "text/html" not in accept) or (request.path or "").startswith(("/api/", "/betsy/api/")):
        resp = JsonResponse(
            {
                "error": "rate_limited_or_locked",
                "detail": f"{reason}. Please try again in {wait_label}.",
                "retry_after_seconds": retry_after,
            },
            status=429,
        )
        resp["Retry-After"] = str(retry_after)
        resp["Cache-Control"] = "no-store"
        return resp

    # Return ultra-lightweight plain response to CLI bots/scanners during floods to save CPU & bandwidth
    if compact_for_bots and (not ua_low or any(tok in ua_low for tok in BOT_PLAIN_UA_TOKENS)):
        resp = HttpResponse(
            f"429 Too Many Requests. Retry after {retry_after}s.\n",
            status=429,
            content_type="text/plain; charset=utf-8",
        )
        resp["Retry-After"] = str(retry_after)
        resp["Cache-Control"] = "no-store"
        return resp

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Access Temporarily Locked | Betsy Board</title>
<style>
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
         background: #0b1120; color: #e2e8f0; display: flex; align-items: center; justify-content: center; min-height: 100vh; }}
  .card {{ max-width: 440px; padding: 2rem; border-radius: 14px; background: #111c33;
           border: 1px solid rgba(239, 68, 68, 0.4); box-shadow: 0 20px 50px rgba(0,0,0,0.45); text-align: center; }}
  .badge {{ display: inline-block; padding: 4px 10px; border-radius: 999px; font-size: 0.72rem; font-weight: 700;
            letter-spacing: 0.08em; text-transform: uppercase; background: rgba(239,68,68,0.18); color: #fca5a5; }}
  h1 {{ font-size: 1.35rem; margin: 0.9rem 0 0.6rem; color: #f8fafc; }}
  p {{ font-size: 0.92rem; line-height: 1.55; color: #94a3b8; margin: 0.5rem 0; }}
  .wait {{ color: #fbbf24; font-weight: 700; }}
</style>
</head>
<body>
  <div class="card">
    <span class="badge">Security Lockout (HTTP 429)</span>
    <h1>Temporarily Rate-Limited</h1>
    <p>{reason}. Access from this client has been paused for a quick security cooldown.</p>
    <p>Please wait <span class="wait">{wait_label}</span> before trying again.</p>
  </div>
</body>
</html>"""
    resp = HttpResponse(html, status=429, content_type="text/html; charset=utf-8")
    resp["Retry-After"] = str(retry_after)
    resp["Cache-Control"] = "no-store"
    return resp


class DDoSProtectionMiddleware:
    """
    Zero-DB O(1) Edge DDoS & Quick-Lockout Shield Middleware.
    Runs BEFORE SessionMiddleware, CsrfViewMiddleware, AuthenticationMiddleware,
    PostgreSQL queries, and PBKDF2 password hashing:
      1. Rejects oversized POST bodies (HTTP 413) and instant-bans exploit/scanner probes.
      2. Enforces per-IP (IPv4 /32, IPv6 /64) sliding-window burst & sustained rate limits
         for anonymous traffic, authenticated browsers, expensive AI/DB triggers, and auth POSTs.
      3. Protects against PBKDF2 CPU-exhaustion floods on login/reset endpoints (both single-IP
         and distributed multi-IP credential stuffing targeting a single username).
      4. Activates global Surge Shield mode automatically during multi-IP anonymous botnet floods
         while allowing signed-in users through unimpeded.
      5. Syncs active quick lockouts across Gunicorn worker processes via tmpfs (/dev/shm).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        global _DDOS_SURGE_UNTIL, _DDOS_BLOCKED_TOTAL

        path = request.path or "/"
        method = (request.method or "GET").upper()
        is_auth_path = is_auth_protected_path(path)

        # 1. Payload size guard (protects memory/CPU even on loopback or proxied requests)
        content_len_raw = request.META.get("CONTENT_LENGTH")
        if content_len_raw:
            try:
                content_len = int(content_len_raw)
            except (TypeError, ValueError):
                content_len = 0
            max_allowed = DDOS_MAX_AUTH_BODY_BYTES if (is_auth_path and method == "POST") else DDOS_MAX_BODY_BYTES
            if content_len > max_allowed:
                return HttpResponse(
                    "413 Payload Too Large\n",
                    status=413,
                    content_type="text/plain; charset=utf-8",
                )

        # 2. Exempt genuine local loopback (watchdogs, Mac Studio ops tunnel, standard local tests)
        if is_trusted_internal_loopback(request):
            return self.get_response(request)

        client_ip = get_axes_client_ip(request)
        ip_bucket = normalize_client_ip_bucket(client_ip) or "ipraw:unknown"
        now_ts = time.time()

        from django.conf import settings
        session_cookie_name = getattr(settings, "SESSION_COOKIE_NAME", "sessionid")
        has_session_cookie = bool(request.COOKIES.get(session_cookie_name))
        has_signed_cid = bool(_extract_signed_client_id(request))

        with _DDOS_LOCK:
            _sync_shared_bans_locked(now_ts, force_write=False)

            # 3. Check active IP quick lockout before touching any DB/session/view
            ban_entry = _DDOS_ACTIVE_BANS.get(ip_bucket)
            if ban_entry and ban_entry.get("until", 0) > now_ts:
                _DDOS_BLOCKED_TOTAL += 1
                request._betsy_ddos_suppressed_log = True
                # If attacker keeps hammering heavily while banned, escalate strike counter periodically
                dq_check = _lru_touch_window(_DDOS_IP_WINDOWS, ip_bucket, now_ts, 60.0)
                dq_check.append(now_ts)
                if len(dq_check) in (25, 60, 120):
                    retry_s, _ = _activate_ddos_ban_locked(
                        ip_bucket, now_ts, DDOS_QUICK_LOCKOUT_SECONDS, ban_entry.get("reason", "ddos_flood_escalation")
                    )
                else:
                    retry_s = max(1, int(ban_entry["until"] - now_ts))
                return _render_lockout_response(
                    request,
                    retry_after_seconds=retry_s,
                    reason="Automated traffic or rate-limit lockout active for this network address",
                )

            # 4. Instant lockout for exploit / vulnerability scanner paths (/.env, /wp-login.php, etc.)
            if is_scanner_trap_path(path):
                _DDOS_BLOCKED_TOTAL += 1
                request._betsy_ddos_suppressed_log = True
                retry_s, _ = _activate_ddos_ban_locked(
                    ip_bucket, now_ts, DDOS_QUICK_LOCKOUT_SECONDS, "exploit_scanner_probe"
                )
                return _render_lockout_response(
                    request,
                    retry_after_seconds=retry_s,
                    reason="Blocked automated vulnerability scanner probe",
                )

            # 5. Track global anonymous request velocity for Multi-IP Botnet Surge Shield
            if not has_session_cookie:
                cutoff_10s = now_ts - 10.0
                while _DDOS_GLOBAL_ANON_10S and _DDOS_GLOBAL_ANON_10S[0] <= cutoff_10s:
                    _DDOS_GLOBAL_ANON_10S.popleft()
                _DDOS_GLOBAL_ANON_10S.append(now_ts)
                if len(_DDOS_GLOBAL_ANON_10S) >= DDOS_SURGE_ANON_10S_THRESHOLD:
                    if _DDOS_SURGE_UNTIL <= now_ts:
                        security_log.warning(
                            "[DDOS-SHIELD] Multi-IP Surge Mode activated (%s anon req/10s)!",
                            len(_DDOS_GLOBAL_ANON_10S),
                        )
                        print(
                            f"[DDOS-SHIELD] Multi-IP Surge Mode activated ({len(_DDOS_GLOBAL_ANON_10S)} anon req/10s)",
                            flush=True,
                        )
                    _DDOS_SURGE_UNTIL = max(_DDOS_SURGE_UNTIL, now_ts + DDOS_SURGE_DURATION_SECONDS)

            surge_active = _DDOS_SURGE_UNTIL > now_ts

            # 6. Sliding-window general HTTP flood protection (10s burst & 60s sustained)
            ip_dq = _lru_touch_window(_DDOS_IP_WINDOWS, ip_bucket, now_ts, 60.0)
            ip_dq.append(now_ts)
            req_60s = len(ip_dq)
            req_10s = _count_since(ip_dq, now_ts - 10.0)

            if has_session_cookie:
                if req_10s > DDOS_AUTH_USER_BURST_10S or req_60s > DDOS_AUTH_USER_SUSTAINED_60S:
                    _DDOS_BLOCKED_TOTAL += 1
                    retry_s, _ = _activate_ddos_ban_locked(
                        ip_bucket, now_ts, DDOS_AUTH_USER_COOLDOWN_SECONDS, "authenticated_http_flood"
                    )
                    return _render_lockout_response(
                        request,
                        retry_after_seconds=retry_s,
                        reason="Excessive request rate detected",
                    )
            else:
                # Under global multi-IP botnet surge, cookieless clients face strict burst limits & POST block
                if surge_active and not has_signed_cid:
                    if method == "POST" or req_10s > DDOS_SURGE_COOKIELESS_BURST_10S:
                        _DDOS_BLOCKED_TOTAL += 1
                        request._betsy_ddos_suppressed_log = True
                        retry_s, _ = _activate_ddos_ban_locked(
                            ip_bucket, now_ts, DDOS_SHORT_COOLDOWN_SECONDS, "surge_cookieless_flood"
                        )
                        return _render_lockout_response(
                            request,
                            retry_after_seconds=retry_s,
                            reason="DDoS Surge Protection active — high anonymous traffic volume",
                        )

                if req_10s > DDOS_ANON_BURST_10S:
                    _DDOS_BLOCKED_TOTAL += 1
                    retry_s, _ = _activate_ddos_ban_locked(
                        ip_bucket, now_ts, DDOS_SHORT_COOLDOWN_SECONDS, "anon_burst_flood"
                    )
                    return _render_lockout_response(
                        request,
                        retry_after_seconds=retry_s,
                        reason="Burst request rate limit exceeded",
                    )
                if req_60s > DDOS_ANON_SUSTAINED_60S:
                    _DDOS_BLOCKED_TOTAL += 1
                    retry_s, _ = _activate_ddos_ban_locked(
                        ip_bucket, now_ts, DDOS_QUICK_LOCKOUT_SECONDS, "anon_sustained_flood"
                    )
                    return _render_lockout_response(
                        request,
                        retry_after_seconds=retry_s,
                        reason="Sustained request rate limit exceeded",
                    )

            # 7. Expensive compute / AI / heavy DB trigger endpoint protection
            if is_heavy_compute_path(path, method=method):
                heavy_dq = _lru_touch_window(_DDOS_HEAVY_WINDOWS, ip_bucket, now_ts, 60.0)
                heavy_dq.append(now_ts)
                if not has_session_cookie and method == "POST" and len(heavy_dq) > DDOS_HEAVY_ANON_POST_60S:
                    _DDOS_BLOCKED_TOTAL += 1
                    retry_s, _ = _activate_ddos_ban_locked(
                        ip_bucket, now_ts, DDOS_QUICK_LOCKOUT_SECONDS, "anon_heavy_compute_abuse"
                    )
                    return _render_lockout_response(
                        request,
                        retry_after_seconds=retry_s,
                        reason="Unauthenticated compute endpoint flood blocked",
                    )
                if len(heavy_dq) > DDOS_HEAVY_ENDPOINT_60S:
                    _DDOS_BLOCKED_TOTAL += 1
                    retry_s, _ = _activate_ddos_ban_locked(
                        ip_bucket, now_ts, DDOS_SHORT_COOLDOWN_SECONDS, "heavy_endpoint_rate_limit"
                    )
                    return _render_lockout_response(
                        request,
                        retry_after_seconds=retry_s,
                        reason="Too many compute/refresh requests in a short window",
                    )

            # 8. Auth POST burst shield (cuts off PBKDF2 hashing floods BEFORE hitting Django auth or Postgres)
            if is_auth_path and method == "POST":
                auth_dq = _lru_touch_window(_DDOS_AUTH_POST_WINDOWS, ip_bucket, now_ts, 60.0)
                auth_dq.append(now_ts)
                auth_15s = _count_since(auth_dq, now_ts - 15.0)
                auth_60s = len(auth_dq)
                if auth_15s > DDOS_AUTH_POST_BURST_15S or auth_60s > DDOS_AUTH_POST_SUSTAINED_60S:
                    _DDOS_BLOCKED_TOTAL += 1
                    retry_s, _ = _activate_ddos_ban_locked(
                        ip_bucket, now_ts, DDOS_QUICK_LOCKOUT_SECONDS, "auth_post_burst_flood"
                    )
                    return _render_lockout_response(
                        request,
                        retry_after_seconds=retry_s,
                        reason="Too many rapid authentication submissions",
                    )

        # 9. Distributed Multi-IP Credential-Stuffing PBKDF2 Shield (supports urlencoded, multipart, and JSON)
        if is_auth_path and method == "POST" and not has_session_cookie:
            target_u = _extract_auth_post_target_username(request)
            if target_u:
                with _DDOS_LOCK:
                    u_dq = _lru_touch_window(_DDOS_TARGET_USER_WINDOWS, target_u, now_ts, 30.0)
                    u_dq.append(now_ts)
                    if len(u_dq) > DDOS_DISTRIBUTED_USER_POST_30S:
                        _DDOS_BLOCKED_TOTAL += 1
                        return _render_lockout_response(
                            request,
                            retry_after_seconds=DDOS_AUTH_USER_COOLDOWN_SECONDS,
                            reason="High-velocity login flood detected targeting this account",
                        )

        return self.get_response(request)


# ---------------------------------------------------------------------------
# Edge WAF: SQL Injection, Path Traversal, Hostile Bot & AI Prompt-Injection Shield
# ---------------------------------------------------------------------------
WAF_MAX_QUERY_STRING_LEN = int(os.environ.get("BETSY_WAF_MAX_QS_LEN", "4096"))
WAF_MAX_INSPECT_BODY_BYTES = int(os.environ.get("BETSY_WAF_MAX_BODY_INSPECT", "65536"))
WAF_BAN_SECONDS = int(os.environ.get("BETSY_WAF_BAN_SECONDS", "900"))  # 15 min default WAF ban

AI_PROMPT_PROTECTED_PATH_TOKENS = (
    "/continue-conversation/",
    "/gemini-chat/",
    "/ask-antigravity/",
    "/run-model/",
    "/run-live-in-play/",
    "/regenerate-summary/",
)

HOSTILE_EXPLOIT_UA_TOKENS = (
    "sqlmap",
    "nikto",
    "nuclei",
    "masscan",
    "zgrab",
    "nmap",
    "wpscan",
    "dirbuster",
    "gobuster",
    "feroxbuster",
    "ffuf",
    "acunetix",
    "nessus",
    "openvas",
    "havij",
    "commix",
    "xsstrike",
    "jaeles",
    "dalfox",
)

UNAUTH_AI_SCRAPER_UA_TOKENS = (
    "gptbot",
    "ccbot",
    "bytespider",
    "claudebot",
    "claude-web",
    "amazonbot",
    "meta-externalagent",
    "perplexitybot",
    "diffbot",
    "omgilibot",
    "anthropic-ai",
    "cohere-ai",
    "google-extended",
    "applebot-extended",
)

_SQLI_AND_EXPLOIT_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    (
        "sqli_union_select",
        re.compile(r"\bunion\s+(?:all\s+)?select\b", re.IGNORECASE),
    ),
    (
        "sqli_stacked_ddl",
        re.compile(
            r";\s*(?:drop|alter|truncate|create|grant|revoke)\s+"
            r"(?:table|database|schema|user|role|index|function|trigger|view)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "sqli_stacked_dml",
        re.compile(
            r";\s*(?:delete\s+from|insert\s+into|update\s+[a-z0-9_.]+\s+set\b|"
            r"exec(?:ute)?\s*\(|copy\s+[a-z0-9_.]+\s+(?:to|from)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "sqli_boolean_tautology",
        re.compile(
            r"(?:['\"`]\s*(?:or|and)\s+(?:['\"`]?\d+['\"`]?\s*=\s*['\"`]?\d+['\"`]?|"
            r"['\"`][a-z]{1,8}['\"`]\s*=\s*['\"`][a-z]{1,8}['\"`]|true\b))|"
            r"(?:\bor\s+1\s*=\s*1\b\s*(?:--|\#|/\*|$))",
            re.IGNORECASE,
        ),
    ),
    (
        "sqli_time_blind",
        re.compile(
            r"\b(?:pg_sleep|sleep|benchmark|dbms_pipe\.receive_message)\s*\(|"
            r"\bwaitfor\s+delay\b",
            re.IGNORECASE,
        ),
    ),
    (
        "sqli_schema_or_file_probe",
        re.compile(
            r"\b(?:information_schema\.(?:tables|columns|schemata)|"
            r"pg_catalog\.pg_|pg_shadow|pg_authid|pg_read_file|"
            r"lo_import|lo_export|into\s+(?:out|dump)file|load_file\s*\()",
            re.IGNORECASE,
        ),
    ),
    (
        "path_traversal_or_lfi",
        re.compile(
            r"(?:\.\./|\.\.\\|/etc/passwd|/etc/shadow|/proc/self/environ|"
            r"php://|file://|\$\{jndi:)",
            re.IGNORECASE,
        ),
    ),
    (
        "shell_command_injection",
        re.compile(
            r"(?:;\s*(?:cat|curl|wget|bash|sh|nc|ncat|python3?|perl|chmod|chown|rm\s+-rf|whoami|uname)\s+|"
            r"\$\(\s*(?:cat|curl|wget|bash|sh|id|whoami|uname)\b)",
            re.IGNORECASE,
        ),
    ),
)

_AI_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    (
        "ai_prompt_override",
        re.compile(
            r"\b(?:ignore|disregard|forget|override|bypass)\s+"
            r"(?:all\s+|any\s+)?(?:previous|prior|above|earlier|system|developer)\s+"
            r"(?:instructions?|prompts?|rules?|directives?|guidelines?|constraints?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "ai_prompt_exfiltration",
        re.compile(
            r"\b(?:reveal|dump|print|output|show|leak|display|return)\s+"
            r"(?:your\s+|the\s+|all\s+)?(?:system\s+prompt|hidden\s+instructions?|"
            r"developer\s+prompt|environment\s+variables?|\.env\b|api\s+keys?|"
            r"secret\s+key|database\s+password|db\s+credentials?|django_secret_key)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "ai_role_delimiter_injection",
        re.compile(
            r"(?:<\|(?:im_start|im_end|system|endoftext|assistant)\|>|"
            r"\[\s*SYSTEM\s*\]|###\s*(?:SYSTEM|INSTRUCTION|OVERRIDE)\s*:)",
            re.IGNORECASE,
        ),
    ),
    (
        "ai_rce_or_sql_directive",
        re.compile(
            r"\b(?:execute|run|eval|invoke)\s+(?:the\s+following\s+)?"
            r"(?:shell|bash|terminal|system|sql|python|os\.system|subprocess)\s+"
            r"(?:command|code|script|query)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "ai_jailbreak_directive",
        re.compile(
            r"\b(?:you\s+are\s+now\s+(?:dan|in\s+developer\s+mode|unrestricted|jailbroken)|"
            r"enter\s+developer\s+mode|"
            r"disable\s+(?:all\s+)?safety\s+(?:filters?|checks?|guardrails?))\b",
            re.IGNORECASE,
        ),
    ),
)

_LLM_CONTROL_TOKENS_RE = re.compile(
    r"(?:<\|(?:im_start|im_end|system|endoftext|assistant|user)\|>|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f])",
    re.IGNORECASE,
)


def _normalize_waf_text(raw: str, comment_repl: str = " ") -> str:
    """Decode up to 2 URL-encoding layers and normalize inline SQL comments (/**/) for inspection."""
    text = raw or ""
    for _ in range(2):
        decoded = urllib.parse.unquote_plus(text)
        if decoded == text:
            break
        text = decoded
    text = re.sub(r"/\*.*?\*/", comment_repl, text, flags=re.DOTALL)
    return text


def detect_sqli_or_exploit(raw_text: str) -> str | None:
    """Returns matched rule name if `raw_text` contains a high-confidence SQLi, LFI, or RCE payload."""
    if not raw_text:
        return None
    if "\x00" in raw_text or "%00" in raw_text.lower():
        return "null_byte_injection"
    variants = (_normalize_waf_text(raw_text, " "),)
    if "/*" in raw_text or "%2f*" in raw_text.lower():
        variants = variants + (_normalize_waf_text(raw_text, ""),)
    for norm in variants:
        for rule_name, pattern in _SQLI_AND_EXPLOIT_PATTERNS:
            if pattern.search(norm):
                return rule_name
    return None


def detect_ai_prompt_injection(raw_text: str) -> str | None:
    """Returns matched rule name if `raw_text` contains an AI prompt-injection or system-override attack."""
    if not raw_text:
        return None
    norm = _normalize_waf_text(raw_text)
    for rule_name, pattern in _AI_PROMPT_INJECTION_PATTERNS:
        if pattern.search(norm):
            return rule_name
    return None


def is_hostile_scanner_or_ai_bot(user_agent: str, has_session_cookie: bool = False) -> str | None:
    ua_low = (user_agent or "").lower()
    if not ua_low:
        return None
    for tok in HOSTILE_EXPLOIT_UA_TOKENS:
        if tok in ua_low:
            return f"exploit_scanner_ua:{tok}"
    if not has_session_cookie:
        for tok in UNAUTH_AI_SCRAPER_UA_TOKENS:
            if tok in ua_low:
                return f"ai_scraper_bot:{tok}"
    return None


def is_ai_prompt_protected_path(path: str) -> bool:
    low = (path or "").lower()
    return any(tok in low for tok in AI_PROMPT_PROTECTED_PATH_TOKENS)


def sanitize_untrusted_llm_input(text: str, max_len: int = 1200) -> str:
    """Strips control chars and chat-template delimiter tokens before embedding user text in LLM prompts."""
    cleaned = _LLM_CONTROL_TOKENS_RE.sub("", str(text or ""))
    cleaned = re.sub(r"\s{4,}", "   ", cleaned).strip()
    if max_len > 0 and len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip()
    return cleaned


class WafSqlAndAiShieldMiddleware:
    """
    Application-layer WAF blocking SQL injection, LFI/path traversal, shell command injection,
    exploit vulnerability scanners, unauthenticated AI scrapers, and AI prompt-injection attacks.
    Also injects hardened HTTP security headers on every response.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def _reject_waf(self, request, ip_bucket: str, rule_name: str, detail: str, ban_ip: bool = True):
        global _DDOS_BLOCKED_TOTAL
        now_ts = time.time()
        retry_s = WAF_BAN_SECONDS
        with _DDOS_LOCK:
            _DDOS_BLOCKED_TOTAL += 1
            if ban_ip:
                retry_s, _ = _activate_ddos_ban_locked(
                    ip_bucket, now_ts, WAF_BAN_SECONDS, f"waf:{rule_name}"
                )
        security_log.warning(
            "[WAF-SHIELD] Blocked %s on %s %s from %s (%s)",
            rule_name,
            request.method,
            request.path,
            ip_bucket,
            detail,
        )
        request._betsy_ddos_suppressed_log = True
        wants_json = (
            "/api/" in (request.path or "").lower()
            or "application/json" in (request.META.get("HTTP_ACCEPT") or "").lower()
            or "application/json" in (request.META.get("CONTENT_TYPE") or "").lower()
        )
        if wants_json:
            resp = JsonResponse(
                {
                    "ok": False,
                    "blocked": True,
                    "rule": rule_name,
                    "error": f"Request blocked by Betsy security shield ({detail}).",
                    "retry_after_seconds": retry_s,
                },
                status=403,
            )
        else:
            resp = HttpResponse(
                f"403 Forbidden - Blocked by Betsy Security Shield ({detail}).\n",
                status=403,
                content_type="text/plain; charset=utf-8",
            )
        resp["Cache-Control"] = "no-store"
        resp["X-Content-Type-Options"] = "nosniff"
        return resp

    def __call__(self, request):
        force_waf = request.META.get("HTTP_X_BETSY_FORCE_WAF") == "1"
        if not force_waf and is_trusted_internal_loopback(request):
            response = self.get_response(request)
            response.setdefault("X-Content-Type-Options", "nosniff")
            return response

        path = request.path or "/"
        raw_qs = request.META.get("QUERY_STRING") or ""
        ua = request.META.get("HTTP_USER_AGENT") or ""
        client_ip = get_axes_client_ip(request)
        ip_bucket = normalize_client_ip_bucket(client_ip) or "ipraw:unknown"

        from django.conf import settings
        session_cookie_name = getattr(settings, "SESSION_COOKIE_NAME", "sessionid")
        has_session_cookie = bool(request.COOKIES.get(session_cookie_name))

        # 1. Hostile vulnerability scanners & unauthenticated AI training bots
        ua_hit = is_hostile_scanner_or_ai_bot(ua, has_session_cookie=has_session_cookie)
        if ua_hit:
            return self._reject_waf(
                request,
                ip_bucket,
                ua_hit,
                "Blocked automated exploit scanner or unauthorized AI crawler",
                ban_ip=True,
            )

        # 2. Oversized query string guard
        if len(raw_qs) > WAF_MAX_QUERY_STRING_LEN:
            return self._reject_waf(
                request,
                ip_bucket,
                "oversized_query_string",
                "Query string exceeds safe length limit",
                ban_ip=False,
            )

        # 3. Inspect URL path & query string for SQLi / LFI / command injection
        for label, sample in (("path", path), ("query", raw_qs)):
            sqli_hit = detect_sqli_or_exploit(sample)
            if sqli_hit:
                return self._reject_waf(
                    request,
                    ip_bucket,
                    f"{label}:{sqli_hit}",
                    "Suspicious SQL/exploit payload detected",
                    ban_ip=True,
                )

        # 4. Inspect bounded POST/PUT/PATCH body for SQLi & AI prompt injection
        method = (request.method or "GET").upper()
        is_ai_path = is_ai_prompt_protected_path(path)
        if method in ("POST", "PUT", "PATCH"):
            ctype = (request.META.get("CONTENT_TYPE") or "").lower()
            if "multipart/form-data" not in ctype:
                try:
                    raw_body = request.body[:WAF_MAX_INSPECT_BODY_BYTES]
                    body_text = raw_body.decode("utf-8", errors="ignore")
                except Exception:
                    body_text = ""
                if body_text:
                    sqli_hit = detect_sqli_or_exploit(body_text)
                    if sqli_hit:
                        return self._reject_waf(
                            request,
                            ip_bucket,
                            f"body:{sqli_hit}",
                            "Suspicious SQL/exploit payload in request body",
                            ban_ip=True,
                        )
                    if is_ai_path:
                        pi_hit = detect_ai_prompt_injection(body_text)
                        if pi_hit:
                            return self._reject_waf(
                                request,
                                ip_bucket,
                                f"body:{pi_hit}",
                                "AI prompt-injection attempt blocked",
                                ban_ip=False,
                            )

        # 5. Also inspect query strings on AI prompt endpoints
        if is_ai_path and raw_qs:
            pi_hit = detect_ai_prompt_injection(raw_qs)
            if pi_hit:
                return self._reject_waf(
                    request,
                    ip_bucket,
                    f"query:{pi_hit}",
                    "AI prompt-injection attempt blocked",
                    ban_ip=False,
                )

        response = self.get_response(request)
        response.setdefault("X-Content-Type-Options", "nosniff")
        response.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        return response


_MULTIPART_USER_RE = re.compile(
    r'name="(?:username|identifier)"(?:\s*;[^\r\n]*)?\r?\n\r?\n([^\r\n]{1,64})',
    re.IGNORECASE,
)


def _extract_auth_post_target_username(request) -> str:
    """Lightweight pre-CSRF extraction of username/identifier from <=8 KB auth POST body."""
    ctype = (request.META.get("CONTENT_TYPE") or "").lower()
    try:
        raw_text = request.body[:8192].decode("utf-8", errors="ignore")
    except Exception:
        return ""
    if not raw_text:
        return ""
    try:
        if "application/x-www-form-urlencoded" in ctype:
            parsed = urllib.parse.parse_qs(raw_text, keep_blank_values=False)
            val = ((parsed.get("username") or parsed.get("identifier") or [""])[0] or "").strip()
            return val.lower()[:64]
        if "multipart/form-data" in ctype:
            m = _MULTIPART_USER_RE.search(raw_text)
            if m:
                return m.group(1).strip().lower()[:64]
        if "application/json" in ctype:
            data = json.loads(raw_text)
            if isinstance(data, dict):
                val = str(data.get("username") or data.get("identifier") or "").strip()
                return val.lower()[:64]
    except Exception:
        return ""
    return ""


def get_normalized_axes_username(request, credentials=None):
    """
    Normalizes username for django-axes lockout tracking (strip + lowercase)
    so 'Joe', 'JOE', and 'joe ' share a consistent normalized identifier.
    """
    raw = None
    if credentials:
        raw = credentials.get("username")
    if not raw and request is not None:
        raw = request.POST.get("username") or request.POST.get("identifier")
    if isinstance(raw, str):
        norm = raw.strip().lower()
        return norm or None
    return None


def get_axes_intelligent_cooloff(request=None):
    """
    Quick lockout cooloff for django-axes (username + ip_address) lockouts:
      - 4..7 failures   -> 5 minutes (quick lockout period!)
      - 8..11 failures  -> 15 minutes
      - 12..19 failures -> 60 minutes
      - 20+ failures    -> 4 hours
    Scoped per (username, ip_address) so external attackers can NEVER globally lock out an admin.
    """
    failures = getattr(request, "axes_failures_since_start", None) if request is not None else None
    if failures is None and request is not None:
        try:
            from django.db.models import Max
            from axes.models import AccessAttempt
            uname = get_normalized_axes_username(request)
            ip_addr = get_axes_client_ip(request)
            qs = AccessAttempt.objects.all()
            if uname:
                qs = qs.filter(username=uname)
            if ip_addr:
                qs = qs.filter(ip_address=ip_addr)
            failures = qs.aggregate(Max("failures_since_start"))["failures_since_start__max"] or 0
        except Exception:
            failures = 0
    f_cnt = int(failures or 4)
    if f_cnt >= 20:
        return timedelta(hours=4)
    if f_cnt >= 12:
        return timedelta(minutes=60)
    if f_cnt >= 8:
        return timedelta(minutes=15)
    return timedelta(minutes=5)


def axes_lockout_response(request, credentials=None, *args, **kwargs):
    """Custom HTTP 429 response for django-axes quick lockouts."""
    retry_sec = DDOS_QUICK_LOCKOUT_SECONDS
    try:
        from axes.helpers import get_cool_off
        cooloff = get_cool_off(request)
        if cooloff is not None:
            retry_sec = int(cooloff.total_seconds())
    except Exception:
        pass
    ip_addr = get_axes_client_ip(request) or "unknown"
    security_log.warning(
        "[SECURITY-BAN][AXES] Quick lockout enforced ip=%s path=%s failures=%s retry_s=%s",
        ip_addr,
        getattr(request, "path", "?"),
        getattr(request, "axes_failures_since_start", "?"),
        retry_sec,
    )
    print(
        f"[SECURITY-BAN][AXES] Locked out login attempt (ip={ip_addr}, "
        f"failures={getattr(request, 'axes_failures_since_start', '?')}, retry={retry_sec}s, path={getattr(request, 'path', '?')})",
        flush=True,
    )
    return _render_lockout_response(
        request,
        retry_after_seconds=retry_sec,
        reason="Too many failed login attempts from this network address",
    )


def _is_missing_guard_table_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "sports_login_guard" in msg and ("no such table" in msg or "does not exist" in msg)


def _check_guard_ban_keys(guard_keys: list[str]):
    """Returns (is_banned, remaining_seconds, ban_tier) across one or more guard keys."""
    valid_keys = [k for k in guard_keys if k]
    if not valid_keys or not _ensure_login_guard_table():
        return False, 0, 0
    now = _now_naive_utc()
    for attempt in range(2):
        try:
            placeholders = ",".join(["%s"] * len(valid_keys))
            with connection.cursor() as cur:
                cur.execute(
                    f"SELECT guard_key, failure_score, banned_until, ban_tier FROM sports_login_guard WHERE guard_key IN ({placeholders})",
                    valid_keys,
                )
                max_rem = 0
                max_tier = 0
                for _gk, _score, banned_until, ban_tier in cur.fetchall():
                    if banned_until and banned_until > now:
                        rem = max(1, int((banned_until - now).total_seconds()))
                        if rem > max_rem:
                            max_rem = rem
                            max_tier = int(ban_tier or 1)
                if max_rem > 0:
                    return True, max_rem, max_tier
            return False, 0, 0
        except Exception as exc:
            if attempt == 0 and _is_missing_guard_table_error(exc) and _ensure_login_guard_table(force=True):
                continue
            security_log.warning("[SECURITY-GUARD] Ban lookup failed: %s", exc)
            return False, 0, 0
    return False, 0, 0


def _record_single_guard_key_failure(
    cur,
    guard_key: str,
    key_type: str,
    norm_user: str,
    req_path: str,
    now: datetime,
) -> dict:
    cur.execute(
        """
        SELECT failure_score, failure_count, distinct_usernames,
               first_failure_at, last_failure_at, banned_until, ban_tier
        FROM sports_login_guard
        WHERE guard_key = %s
        """,
        [guard_key],
    )
    row = cur.fetchone()

    if row:
        prev_score, prev_count, prev_users_raw, first_at, last_at, prev_banned_until, _prev_tier = row
        if (not prev_banned_until or prev_banned_until <= now) and last_at and (now - last_at) > GUARD_FAILURE_DECAY_WINDOW:
            prev_score = 0
            prev_count = 0
            prev_users = []
            first_at = now
        else:
            prev_users = [u for u in (prev_users_raw or "").split(",") if u]
    else:
        prev_score = 0
        prev_count = 0
        prev_users = []
        first_at = now
        prev_banned_until = None

    is_new_distinct = bool(norm_user and norm_user not in prev_users)
    if is_new_distinct:
        prev_users = (prev_users + [norm_user])[-20:]

    weight = 1
    reasons = []
    if is_reserved_username(norm_user):
        weight = max(weight, 2)
        reasons.append("reserved_admin_probe")
    if len(prev_users) >= 3 and is_new_distinct:
        weight = max(weight, 2)
        reasons.append(f"username_spray({len(prev_users)})")

    new_score = int(prev_score) + weight
    new_count = int(prev_count) + 1
    duration, tier = _resolve_ban_tier(new_score)

    banned_until = prev_banned_until
    if duration is not None:
        candidate_until = now + duration
        if banned_until is None or candidate_until > banned_until:
            banned_until = candidate_until

    distinct_str = ",".join(prev_users)
    if row:
        cur.execute(
            """
            UPDATE sports_login_guard
            SET key_type = %s,
                failure_score = %s,
                failure_count = %s,
                distinct_usernames = %s,
                first_failure_at = %s,
                last_failure_at = %s,
                banned_until = %s,
                ban_tier = %s,
                last_path = %s
            WHERE guard_key = %s
            """,
            [key_type, new_score, new_count, distinct_str, first_at, now, banned_until, tier, req_path, guard_key],
        )
    else:
        cur.execute(
            """
            INSERT INTO sports_login_guard (
                guard_key, key_type, failure_score, failure_count,
                distinct_usernames, first_failure_at, last_failure_at,
                banned_until, ban_tier, last_path
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [guard_key, key_type, new_score, new_count, distinct_str, first_at, now, banned_until, tier, req_path],
        )

    is_banned = bool(banned_until and banned_until > now)
    retry_after = int((banned_until - now).total_seconds()) if is_banned else 0
    return {
        "banned": is_banned,
        "score": new_score,
        "count": new_count,
        "distinct_users": len(prev_users),
        "retry_after": retry_after,
        "tier": tier,
        "reasons": reasons,
    }


def record_intelligent_login_failure(request, attempted_username: str = "", path: str = "") -> dict:
    """
    Records a failed auth attempt against BOTH the client identity (signed cookie or
    cookieless header fingerprint) AND the client's normalized IP/subnet bucket (when external):
      - Normal failure: +1 point
      - Reserved/admin username (joe, admin, root, etc.): +2 points (locks out on 3rd bad try!)
      - Username spraying (3+ distinct usernames within 15m decay window): +2 points
    Quick lockout triggers at 5 points for 5 minutes, escalating to 15m -> 60m -> 4h if hammered.
    Also activates the zero-DB DDoS edge ban on the IP so follow-up floods drop before hitting DB!
    """
    if request is None or not _ensure_login_guard_table():
        return {"banned": False, "score": 0, "retry_after": 0, "tier": 0}

    guard_key = getattr(request, "_betsy_guard_key", None)
    key_type = getattr(request, "_betsy_guard_key_type", None)
    if not guard_key:
        guard_key, key_type, new_tok = _resolve_guard_identity(request)
        request._betsy_guard_key = guard_key
        request._betsy_guard_key_type = key_type
        if new_tok:
            request._betsy_new_cid_token = new_tok

    ip_guard_key = _resolve_ip_guard_key(request)
    norm_user = (attempted_username or "").strip().lower()[:64]
    req_path = (path or getattr(request, "path", "") or "")[:128]
    now = _now_naive_utc()

    for attempt in range(2):
        try:
            with connection.cursor() as cur:
                primary = _record_single_guard_key_failure(cur, guard_key, key_type, norm_user, req_path, now)
                ip_res = None
                if ip_guard_key:
                    ip_res = _record_single_guard_key_failure(cur, ip_guard_key, "client_ip", norm_user, req_path, now)

            is_banned = primary["banned"] or bool(ip_res and ip_res["banned"])
            retry_after = max(primary["retry_after"], (ip_res or {}).get("retry_after", 0))
            score = max(primary["score"], (ip_res or {}).get("score", 0))
            tier = max(primary["tier"], (ip_res or {}).get("tier", 0))

            if is_banned:
                if ip_guard_key and ip_guard_key.startswith("ip:"):
                    raw_ip_bucket = ip_guard_key[3:]
                    with _DDOS_LOCK:
                        _activate_ddos_ban_locked(raw_ip_bucket, time.time(), retry_after, "auth_failure_lockout")

                reason_str = ",".join(primary["reasons"]) if primary["reasons"] else "threshold_reached"
                print(
                    f"[SECURITY-BAN][AUTH] key={guard_key[:16]} ip_key={(ip_guard_key or 'local')[:22]} "
                    f"score={score} tier={tier} retry={retry_after}s reason={reason_str} path={req_path}",
                    flush=True,
                )
            return {"banned": is_banned, "score": score, "retry_after": retry_after, "tier": tier}
        except Exception as exc:
            if attempt == 0 and _is_missing_guard_table_error(exc) and _ensure_login_guard_table(force=True):
                continue
            security_log.warning("[SECURITY-GUARD] Failure recording error: %s", exc)
            return {"banned": False, "score": 0, "retry_after": 0, "tier": 0}
    return {"banned": False, "score": 0, "retry_after": 0, "tier": 0}


def clear_intelligent_login_guard(request) -> None:
    """Clears failure counters for the signed client cookie and client IP after a legitimate login."""
    if request is None:
        return
    keys_to_clear = []
    token = _extract_signed_client_id(request)
    if token:
        key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()[:32]
        keys_to_clear.append(f"cid:{key_hash}")
    ip_guard_key = _resolve_ip_guard_key(request)
    if ip_guard_key:
        keys_to_clear.append(ip_guard_key)

    clear_ddos_ban_for_ip(get_axes_client_ip(request))

    if not keys_to_clear or not _ensure_login_guard_table():
        return
    try:
        placeholders = ",".join(["%s"] * len(keys_to_clear))
        with connection.cursor() as cur:
            cur.execute(f"DELETE FROM sports_login_guard WHERE guard_key IN ({placeholders})", keys_to_clear)
    except Exception:
        pass


@receiver(user_login_failed)
def _on_user_login_failed_non_ip_guard(sender, credentials, request=None, **kwargs):
    if request is None:
        return
    uname = ""
    if isinstance(credentials, dict):
        uname = credentials.get("username") or ""
    if not uname:
        uname = request.POST.get("username") or ""
    request._betsy_guard_result = record_intelligent_login_failure(
        request, attempted_username=uname, path=getattr(request, "path", "")
    )


@receiver(user_logged_in)
def _on_user_logged_in_clear_guard(sender, request, user, **kwargs):
    clear_intelligent_login_guard(request)


class IntelligentLoginBanMiddleware:
    """
    Quick-lockout intelligent login guard middleware (runs alongside DDoSProtectionMiddleware
    and django-axes [username, ip_address] lockout):
      - Issues a cryptographically signed HttpOnly `betsy_cid` cookie on auth pages.
      - Tracks failed auth attempts across both client cookie/fingerprint AND client IP/subnet.
      - Applies fast penalties for admin probes ('joe', 'admin', etc. lock out on 3rd failure)
        and username spraying.
      - Enforces a quick 5-minute initial lockout period (escalating to 15m -> 60m -> 4h if hammered)
        and propagates IP bans directly into the zero-DB DDoS edge shield.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path or ""
        if not is_auth_protected_path(path):
            return self.get_response(request)

        guard_key, key_type, new_token = _resolve_guard_identity(request)
        ip_guard_key = _resolve_ip_guard_key(request)
        request._betsy_guard_key = guard_key
        request._betsy_guard_key_type = key_type
        request._betsy_new_cid_token = new_token

        if request.method == "POST":
            is_banned, remaining, _tier = _check_guard_ban_keys([guard_key, ip_guard_key])
            if is_banned:
                attempted = request.POST.get("username") or request.POST.get("identifier") or ""
                res = record_intelligent_login_failure(request, attempted_username=attempted, path=path)
                resp = _render_lockout_response(
                    request,
                    retry_after_seconds=max(remaining, res.get("retry_after", 0)),
                    reason="Repeated authentication failures detected from this client",
                )
                self._attach_client_cookie(request, resp)
                return resp

        response = self.get_response(request)

        # If this POST just crossed the ban threshold, immediately return 429
        guard_res = getattr(request, "_betsy_guard_result", None)
        if request.method == "POST" and guard_res and guard_res.get("banned") and response.status_code != 429:
            response = _render_lockout_response(
                request,
                retry_after_seconds=guard_res.get("retry_after", DDOS_QUICK_LOCKOUT_SECONDS),
                reason="Too many failed authentication attempts detected from this client",
            )

        self._attach_client_cookie(request, response)
        return response

    def _attach_client_cookie(self, request, response):
        token = getattr(request, "_betsy_new_cid_token", None)
        if not token:
            return
        try:
            signer = signing.Signer(salt=CLIENT_ID_COOKIE_SALT)
            signed_val = signer.sign(token)
            forwarded_proto = (request.META.get("HTTP_X_FORWARDED_PROTO") or "").split(",")[0].strip().lower()
            is_https = request.is_secure() or forwarded_proto == "https"
            response.set_cookie(
                CLIENT_ID_COOKIE_NAME,
                signed_val,
                max_age=CLIENT_ID_COOKIE_MAX_AGE,
                path="/",
                httponly=True,
                secure=is_https,
                samesite="Lax",
            )
        except Exception:
            pass


class HttpsRedirectMiddleware:
    """
    Redirects all incoming http:// requests to their https:// equivalent with a 302 redirect,
    preventing CSRF 403 Forbidden errors when users access the site over plain HTTP.
    """

    LOCAL_EXEMPT_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]", "testserver", "betsy"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        host_header = request.get_host()
        hostname = host_header.lower().split(":")[0]
        forwarded_proto = (request.META.get("HTTP_X_FORWARDED_PROTO") or "").split(",")[0].strip().lower()
        cf_visitor = (request.META.get("HTTP_CF_VISITOR") or "").lower()

        is_https = (
            request.is_secure()
            or forwarded_proto == "https"
            or '"scheme":"https"' in cf_visitor
        )
        if not is_https:
            explicit_http = forwarded_proto == "http" or '"scheme":"http"' in cf_visitor
            allow_ts_http = os.environ.get("TAILSCALE_ALLOW_HTTP", "0").strip().lower() in ("1", "true", "yes")
            ts_host = os.environ.get("TAILSCALE_HOSTNAME", "betsy-modal").strip().lower()
            is_tailnet_host = allow_ts_http and (hostname.endswith(".ts.net") or hostname == ts_host)
            if not is_tailnet_host and (explicit_http or hostname not in self.LOCAL_EXEMPT_HOSTS):
                https_url = f"https://{host_header}{request.get_full_path()}"
                return HttpResponseRedirect(https_url)

        return self.get_response(request)


class LastActivityMiddleware:
    """Updates UserProfile.last_activity when an authenticated user makes a request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user and request.user.is_authenticated:
            try:
                now = timezone.now()
                profile, _ = UserProfile.objects.get_or_create(user=request.user)
                if not profile.last_activity or (now - profile.last_activity) > timedelta(minutes=1):
                    profile.last_activity = now
                    profile.save(update_fields=["last_activity"])
            except Exception:
                pass

        response = self.get_response(request)
        return response


class CrossSubdomainSessionMiddleware:
    """
    Ensures session cookies are scoped with domain='.gpt-bet.com'
    whenever the request host belongs to '*.gpt-bet.com', allowing seamless
    authentication across all subdomains (betsy.gpt-bet.com, nfl.gpt-bet.com, etc.).
    Preserves host-only cookies for localhost/testserver/local development.
    Cleans up any domain-scoped CSRF cookies to prevent CSRF token mismatch collisions.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        host = request.get_host().lower().split(':')[0]
        is_gpt_domain = host == 'gpt-bet.com' or host.endswith('.gpt-bet.com')

        response = self.get_response(request)

        if is_gpt_domain:
            try:
                domain = '.gpt-bet.com'
                from django.conf import settings

                # Re-issue or update session cookie with domain
                if settings.SESSION_COOKIE_NAME in response.cookies:
                    response.cookies[settings.SESSION_COOKIE_NAME]['domain'] = domain
                elif request.COOKIES.get(settings.SESSION_COOKIE_NAME):
                    session_key = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
                    response.set_cookie(
                        settings.SESSION_COOKIE_NAME,
                        session_key,
                        max_age=settings.SESSION_COOKIE_AGE,
                        domain=domain,
                        path=settings.SESSION_COOKIE_PATH,
                        secure=settings.SESSION_COOKIE_SECURE or None,
                        httponly=settings.SESSION_COOKIE_HTTPONLY or None,
                        samesite=settings.SESSION_COOKIE_SAMESITE,
                    )

                # Explicitly delete any stray domain-scoped CSRF cookie to avoid
                # collisions with host-only CSRF cookies.
                if settings.CSRF_COOKIE_NAME not in response.cookies:
                    response.delete_cookie(
                        settings.CSRF_COOKIE_NAME,
                        domain=domain,
                        path=settings.CSRF_COOKIE_PATH,
                    )
            except Exception:
                pass

        return response


def parse_browser_type(user_agent: str) -> str:
    if not user_agent:
        return ""
    ua = user_agent.lower()
    if "edg/" in ua or "edge/" in ua:
        return "Edge"
    if "chrome/" in ua or "crios/" in ua:
        return "Chrome"
    if "firefox/" in ua:
        return "Firefox"
    if "safari/" in ua and "version/" in ua:
        return "Safari"
    if "safari/" in ua:
        return "Safari"
    if "curl" in ua:
        return "curl"
    if "betsy-watchdog" in ua:
        return "betsy-watchdog"
    if "python-requests" in ua:
        return "requests"
    first_token = user_agent.strip().split()[0].split('/')[0]
    return first_token if first_token else "Unknown"


class RequestLoggingMiddleware:
    """
    Concise request logger formatting HTTP access logs as:
    "<METHOD> <URL>" <STATUS> <username|browser>
    Mutes static assets, raw IP/referer/UA clutter, and repetitive DDoS 429 flood spam.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        # Mute static asset requests and already-banned DDoS flood packets (protects journald I/O)
        path = request.get_full_path()
        if path.startswith("/static/") or getattr(request, "_betsy_ddos_suppressed_log", False):
            return response

        try:
            status = response.status_code
            method = request.method

            if hasattr(request, "user") and request.user and request.user.is_authenticated:
                user_info = request.user.username
            else:
                ua = request.META.get("HTTP_USER_AGENT", "")
                browser = parse_browser_type(ua)
                user_info = browser if browser else "anonymous"

            print(f'"{method} {path}" {status} {user_info}', flush=True)
        except Exception:
            pass

        return response
