from datetime import timedelta
from django.http import HttpResponseRedirect
from django.utils import timezone
from .models import UserProfile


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

