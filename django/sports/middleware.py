import hashlib
import logging
import secrets
import threading
from datetime import datetime, timedelta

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
GUARD_FAILURE_DECAY_WINDOW = timedelta(minutes=60)
GUARD_PROTECTED_PATHS = frozenset({
    "/accounts/login/",
    "/admin/login/",
    "/forgot-password/",
    "/accounts/forgot-password/",
})

# Intelligent escalating ban tiers triggered starting at 5 error points (non-IP based)
INTELLIGENT_BAN_TIERS = (
    (20, timedelta(days=7), 4),
    (15, timedelta(hours=24), 3),
    (10, timedelta(hours=4), 2),
    (5, timedelta(minutes=30), 1),
)

_GUARD_TABLE_READY = False
_GUARD_TABLE_LOCK = threading.Lock()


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


def _ensure_login_guard_table() -> bool:
    """Idempotently creates the non-IP login guard table in PostgreSQL or SQLite."""
    global _GUARD_TABLE_READY
    if _GUARD_TABLE_READY:
        return True
    with _GUARD_TABLE_LOCK:
        if _GUARD_TABLE_READY:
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
    Computes a strictly non-IP browser/client header fingerprint used ONLY when a POST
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
    Strictly non-IP: uses cryptographically signed browser token cookie when present,
    falling back to composite header fingerprint when cookies are stripped/absent.
    """
    existing_token = _extract_signed_client_id(request)
    if existing_token:
        key_hash = hashlib.sha256(existing_token.encode("utf-8")).hexdigest()[:32]
        return f"cid:{key_hash}", "signed_cookie", None
    fp = _compute_client_fingerprint(request)
    new_token = secrets.token_urlsafe(24)
    return f"fp:{fp}", "cookieless_fp", new_token


def _render_lockout_response(request, retry_after_seconds: int = 1800, reason: str = "Too many failed login attempts"):
    retry_after = max(60, int(retry_after_seconds or 1800))
    mins = max(1, (retry_after + 59) // 60)
    if mins >= 120:
        wait_label = f"{mins // 60} hour(s)"
    else:
        wait_label = f"{mins} minute(s)"

    accept = (request.META.get("HTTP_ACCEPT") or "").lower()
    if "application/json" in accept and "text/html" not in accept:
        resp = JsonResponse(
            {
                "error": "account_or_client_locked",
                "detail": f"Access temporarily locked due to repeated authentication failures. Please try again in {wait_label}.",
                "retry_after_seconds": retry_after,
            },
            status=429,
        )
        resp["Retry-After"] = str(retry_after)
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
    <h1>Authentication Temporarily Locked</h1>
    <p>{reason}. For account protection, login access has been temporarily suspended.</p>
    <p>Please wait <span class="wait">{wait_label}</span> before trying again.</p>
  </div>
</body>
</html>"""
    resp = HttpResponse(html, status=429, content_type="text/html; charset=utf-8")
    resp["Retry-After"] = str(retry_after)
    return resp


def get_normalized_axes_username(request, credentials=None):
    """
    Normalizes username for django-axes non-IP lockout tracking (strip + lowercase)
    so 'Joe', 'JOE', and 'joe ' share a single 5-error lockout counter.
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
    Progressive escalating cooloff for django-axes non-IP username lockouts:
      - 5..9 failures   -> 30 minutes
      - 10..14 failures -> 4 hours
      - 15..19 failures -> 24 hours
      - 20+ failures    -> 7 days
    """
    failures = getattr(request, "axes_failures_since_start", None) if request is not None else None
    if failures is None and request is not None:
        try:
            from django.db.models import Sum
            from axes.models import AccessAttempt
            uname = get_normalized_axes_username(request)
            if uname:
                failures = (
                    AccessAttempt.objects.filter(username=uname).aggregate(Sum("failures_since_start"))[
                        "failures_since_start__sum"
                    ]
                    or 0
                )
        except Exception:
            failures = 0
    dur, _ = _resolve_ban_tier(int(failures or 5))
    return dur or timedelta(minutes=30)


def axes_lockout_response(request, credentials=None, *args, **kwargs):
    """Custom HTTP 429 response for django-axes non-IP progressive lockouts."""
    retry_sec = 1800
    try:
        from axes.helpers import get_cool_off
        cooloff = get_cool_off(request)
        if cooloff is not None:
            retry_sec = int(cooloff.total_seconds())
    except Exception:
        pass
    uname = get_normalized_axes_username(request, credentials) or "<unknown>"
    security_log.warning(
        "[SECURITY-BAN][AXES] Account lockout enforced path=%s failures=%s retry_s=%s",
        getattr(request, "path", "?"),
        getattr(request, "axes_failures_since_start", "?"),
        retry_sec,
    )
    print(
        f"[SECURITY-BAN][AXES] Locked out login attempt (non-IP username rule, "
        f"failures={getattr(request, 'axes_failures_since_start', '?')}, retry={retry_sec}s, path={getattr(request, 'path', '?')})",
        flush=True,
    )
    return _render_lockout_response(
        request,
        retry_after_seconds=retry_sec,
        reason="Too many failed login attempts for this account",
    )


def _check_guard_ban(guard_key: str):
    """Returns (is_banned, remaining_seconds, ban_tier) for a non-IP guard key."""
    if not _ensure_login_guard_table():
        return False, 0, 0
    now = _now_naive_utc()
    try:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT failure_score, banned_until, ban_tier FROM sports_login_guard WHERE guard_key = %s",
                [guard_key],
            )
            row = cur.fetchone()
            if not row:
                return False, 0, 0
            score, banned_until, ban_tier = row
            if banned_until and banned_until > now:
                remaining = int((banned_until - now).total_seconds())
                return True, max(1, remaining), int(ban_tier or 1)
    except Exception as exc:
        security_log.warning("[SECURITY-GUARD] Ban lookup failed: %s", exc)
    return False, 0, 0


def record_intelligent_login_failure(request, attempted_username: str = "", path: str = "") -> dict:
    """
    Records a failed auth attempt against the non-IP client identity (signed cookie or
    cookieless header fingerprint) using intelligent risk scoring:
      - Normal failure: +1 point
      - Reserved/legacy admin bait username (joe, admin, root, etc.): +2 points
      - Username spraying (3+ distinct usernames within decay window): +2 points
    Bans trigger at 5 points and escalate across tiers: 30m -> 4h -> 24h -> 7d.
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

    norm_user = (attempted_username or "").strip().lower()[:64]
    req_path = (path or getattr(request, "path", "") or "")[:128]
    now = _now_naive_utc()

    try:
        with connection.cursor() as cur:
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
                prev_score, prev_count, prev_users_raw, first_at, last_at, prev_banned_until, prev_tier = row
                # Decay old non-banned typos after 60 minutes of quiet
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
                prev_tier = 0

            is_new_distinct = bool(norm_user and norm_user not in prev_users)
            if is_new_distinct:
                prev_users = (prev_users + [norm_user])[-20:]

            # Intelligent non-IP penalty calculation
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
        if is_banned:
            reason_str = ",".join(reasons) if reasons else "threshold_reached"
            print(
                f"[SECURITY-BAN][NON-IP] key={guard_key[:16]} type={key_type} score={new_score} "
                f"count={new_count} distinct_users={len(prev_users)} tier={tier} retry={retry_after}s "
                f"reason={reason_str} path={req_path}",
                flush=True,
            )
        return {"banned": is_banned, "score": new_score, "retry_after": retry_after, "tier": tier}
    except Exception as exc:
        security_log.warning("[SECURITY-GUARD] Failure recording error: %s", exc)
        return {"banned": False, "score": 0, "retry_after": 0, "tier": 0}


def clear_intelligent_login_guard(request) -> None:
    """Clears non-IP failure counter for a signed client cookie after a legitimate login."""
    if request is None or not _ensure_login_guard_table():
        return
    token = _extract_signed_client_id(request)
    if not token:
        return
    key_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()[:32]
    guard_key = f"cid:{key_hash}"
    try:
        with connection.cursor() as cur:
            cur.execute("DELETE FROM sports_login_guard WHERE guard_key = %s", [guard_key])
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
    Non-IP-based intelligent 5-error login ban middleware (runs alongside django-axes
    non-IP username lockout):
      - Issues a cryptographically signed HttpOnly `betsy_cid` cookie on auth pages.
      - Tracks failed logins across ANY usernames per client cookie (or composite
        browser/header fingerprint when a bot strips cookies) in PostgreSQL.
      - Applies intelligent penalties for reserved admin probes & username spraying.
      - Escalates bans across 4 tiers: 5->30m, 10->4h, 15->24h, 20+->7d.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path or ""
        is_auth_path = path in GUARD_PROTECTED_PATHS

        if not is_auth_path:
            return self.get_response(request)

        guard_key, key_type, new_token = _resolve_guard_identity(request)
        request._betsy_guard_key = guard_key
        request._betsy_guard_key_type = key_type
        request._betsy_new_cid_token = new_token

        if request.method == "POST":
            is_banned, remaining, tier = _check_guard_ban(guard_key)
            if is_banned:
                attempted = request.POST.get("username") or request.POST.get("identifier") or ""
                # Escalate if attacker keeps hammering while banned
                res = record_intelligent_login_failure(request, attempted_username=attempted, path=path)
                resp = _render_lockout_response(
                    request,
                    retry_after_seconds=max(remaining, res.get("retry_after", 0)),
                    reason="Repeated authentication failures detected from this client",
                )
                self._attach_client_cookie(request, resp)
                return resp

        response = self.get_response(request)

        # If this POST just crossed the 5-point ban threshold, immediately return 429
        guard_res = getattr(request, "_betsy_guard_result", None)
        if request.method == "POST" and guard_res and guard_res.get("banned") and response.status_code != 429:
            response = _render_lockout_response(
                request,
                retry_after_seconds=guard_res.get("retry_after", 1800),
                reason="Too many failed login attempts detected from this client",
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
            if explicit_http or hostname not in self.LOCAL_EXEMPT_HOSTS:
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


def get_axes_client_ip(request):
    """
    Resolve real client IP address behind Cloudflare Tunnel / reverse proxies.
    Checks HTTP_CF_CONNECTING_IP first, then HTTP_X_FORWARDED_FOR, then REMOTE_ADDR.
    """
    if request is None or not hasattr(request, "META"):
        return None
    cf_ip = (request.META.get("HTTP_CF_CONNECTING_IP") or "").strip()
    if cf_ip:
        return cf_ip.split(",")[0].strip()
    xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


class RequestLoggingMiddleware:
    """
    Concise request logger formatting HTTP access logs as:
    "<METHOD> <URL>" <STATUS> <username|browser>
    Mutes static assets and raw IP/referer/UA clutter.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        # Mute static asset requests
        path = request.get_full_path()
        if path.startswith("/static/"):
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

