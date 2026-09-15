from datetime import timedelta
from django.utils import timezone
from .models import UserProfile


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
    Ensures session and CSRF cookies are scoped with domain='.gpt-bet.com'
    whenever the request host belongs to '*.gpt-bet.com', allowing seamless
    authentication across all subdomains (betsy.gpt-bet.com, nfl.gpt-bet.com, etc.).
    Preserves host-only cookies for localhost/testserver/local development.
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

                # Update CSRF cookie with domain if present
                if settings.CSRF_COOKIE_NAME in response.cookies:
                    response.cookies[settings.CSRF_COOKIE_NAME]['domain'] = domain
                elif request.COOKIES.get(settings.CSRF_COOKIE_NAME):
                    csrf_token = request.COOKIES.get(settings.CSRF_COOKIE_NAME)
                    response.set_cookie(
                        settings.CSRF_COOKIE_NAME,
                        csrf_token,
                        max_age=settings.CSRF_COOKIE_AGE,
                        domain=domain,
                        path=settings.CSRF_COOKIE_PATH,
                        secure=settings.CSRF_COOKIE_SECURE or None,
                        httponly=settings.CSRF_COOKIE_HTTPONLY or None,
                        samesite=settings.CSRF_COOKIE_SAMESITE,
                    )
            except Exception:
                pass

        return response
