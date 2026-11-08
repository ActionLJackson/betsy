import ipaddress
import json
import subprocess
import time
from datetime import timedelta
from django.http import HttpResponseForbidden, HttpResponseRedirect
from django.utils import timezone
from .models import UserProfile


TAILSCALE_IPV4_NET = ipaddress.ip_network("100.64.0.0/10")
TAILSCALE_IPV6_NET = ipaddress.ip_network("fd7a:115c:a1e0::/48")
LOCALHOST_IPS = {
    ipaddress.ip_address("127.0.0.1"),
    ipaddress.ip_address("::1"),
}

_TS_PEER_CACHE = {"ts": 0.0, "ips": set(), "v6_nets": []}


def _get_active_tailscale_peer_endpoints(ttl_seconds: float = 15.0):
    """
    Returns (exact_ips_set, ipv6_64_networks_list) of online Tailscale peers
    from `tailscale status --json`, allowing devices actively connected to the
    Tailnet to access Betsy even when routed via Cloudflare Tunnel.
    """
    now = time.monotonic()
    if now - _TS_PEER_CACHE["ts"] < ttl_seconds:
        return _TS_PEER_CACHE["ips"], _TS_PEER_CACHE["v6_nets"]

    ips = set()
    v6_nets = []
    try:
        proc = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            data = json.loads(proc.stdout)
            peers = list((data.get("Peer") or {}).values())
            self_node = data.get("Self")
            if self_node:
                peers.append(self_node)
            for peer in peers:
                for ts_ip in peer.get("TailscaleIPs") or []:
                    try:
                        ips.add(ipaddress.ip_address(ts_ip.strip()))
                    except ValueError:
                        pass
                if not peer.get("Online") and peer is not self_node:
                    continue
                candidates = []
                cur_addr = (peer.get("CurAddr") or "").strip()
                if cur_addr:
                    candidates.append(cur_addr)
                for addr in peer.get("Addrs") or []:
                    if addr:
                        candidates.append(addr.strip())
                for raw_ep in candidates:
                    host_part = raw_ep
                    if host_part.startswith("[") and "]" in host_part:
                        host_part = host_part[1:host_part.index("]")]
                    elif host_part.count(":") == 1:
                        host_part = host_part.split(":", 1)[0]
                    try:
                        ip_obj = ipaddress.ip_address(host_part)
                        ips.add(ip_obj)
                        if isinstance(ip_obj, ipaddress.IPv6Address):
                            v6_nets.append(ipaddress.ip_network(f"{ip_obj}/64", strict=False))
                    except ValueError:
                        pass
    except Exception:
        pass

    _TS_PEER_CACHE["ts"] = now
    _TS_PEER_CACHE["ips"] = ips
    _TS_PEER_CACHE["v6_nets"] = v6_nets
    return ips, v6_nets


def is_tailscale_authorized_request(request) -> bool:
    """
    Verifies that the request originates from:
      1. Tailscale IP ranges (100.64.0.0/10 or fd7a:115c:a1e0::/48), OR
      2. Pure unproxied localhost (127.0.0.1 / ::1 with no CF-Connecting-IP / X-Forwarded-For), OR
      3. An online Tailscale peer's active endpoint IP (when routed through Cloudflare Tunnel).
    """
    if request is None or not hasattr(request, "META"):
        return False

    cf_ip = (request.META.get("HTTP_CF_CONNECTING_IP") or "").split(",")[0].strip()
    xff_ip = (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
    remote_addr = (request.META.get("REMOTE_ADDR") or "").strip()

    effective_ip_str = cf_ip or xff_ip or remote_addr
    if not effective_ip_str:
        return False

    try:
        ip_obj = ipaddress.ip_address(effective_ip_str)
    except ValueError:
        return False

    # 1. Direct Tailscale CGNAT (100.64.0.0/10) or Tailscale IPv6 ULA (fd7a:115c:a1e0::/48)
    if ip_obj in TAILSCALE_IPV4_NET or ip_obj in TAILSCALE_IPV6_NET:
        return True

    # 2. Pure local loopback (only if NOT forwarded through Cloudflare/proxy)
    if not cf_ip and not xff_ip and ip_obj in LOCALHOST_IPS:
        return True

    # 3. Active online Tailscale peer endpoint IP (for Cloudflare tunnel access from Tailnet devices)
    peer_ips, peer_v6_nets = _get_active_tailscale_peer_endpoints()
    if ip_obj in peer_ips:
        return True
    if isinstance(ip_obj, ipaddress.IPv6Address):
        for net in peer_v6_nets:
            if ip_obj in net:
                return True

    return False


class TailscaleOnlyMiddleware:
    """
    Blocks all requests from outside Tailscale IP ranges / active Tailscale peers.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not is_tailscale_authorized_request(request):
            return HttpResponseForbidden(
                "403 Forbidden: Access is restricted to the Tailscale network."
            )
        return self.get_response(request)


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

        is_tailscale_host = False
        try:
            host_ip = ipaddress.ip_address(hostname.strip("[]"))
            if host_ip in TAILSCALE_IPV4_NET or host_ip in TAILSCALE_IPV6_NET:
                is_tailscale_host = True
        except ValueError:
            pass

        is_https = (
            request.is_secure()
            or forwarded_proto == "https"
            or '"scheme":"https"' in cf_visitor
        )
        if not is_https and not is_tailscale_host:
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

