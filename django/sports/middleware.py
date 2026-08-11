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
