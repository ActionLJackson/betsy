#!/usr/bin/env python3
from sports.models import UserProfile


def resolve_beta_theme_and_host(request):
    """
    Determines whether the request is on one of the beta redesign hosts
    (beta.gpt-bet.com, beta1.gpt-bet.com, beta2.gpt-bet.com, beta3.gpt-bet.com)
    and resolves the active visual theme:
      - beta1.gpt-bet.com -> 'dark'   (Option 1: Obsidian Pro Dark)
      - beta2.gpt-bet.com -> 'medium' (Option 2: Slate Twilight Medium)
      - beta3.gpt-bet.com -> 'light'  (Option 3: Daylight Editorial Light)
      - beta.gpt-bet.com  -> query/cookie override or 'dark'
    """
    host = ""
    try:
        host = request.get_host().split(":")[0].lower()
    except Exception:
        pass

    q_theme = (request.GET.get("theme") or "").lower().strip()
    cookie_theme = (request.COOKIES.get("betsy_beta_theme") or "").lower().strip()

    is_beta_host = host.startswith(("beta.", "beta1.", "beta2.", "beta3.")) or q_theme in (
        "dark", "medium", "light", "beta1", "beta2", "beta3"
    ) or (request.GET.get("preview") or "").lower() == "beta"

    if q_theme in ("dark", "beta1"):
        beta_theme = "dark"
    elif q_theme in ("medium", "beta2", "slate"):
        beta_theme = "medium"
    elif q_theme in ("light", "beta3", "daylight"):
        beta_theme = "light"
    elif host.startswith("beta2."):
        beta_theme = "medium"
    elif host.startswith("beta3."):
        beta_theme = "light"
    elif host.startswith("beta1."):
        beta_theme = "dark"
    elif cookie_theme in ("dark", "medium", "light"):
        beta_theme = cookie_theme
    else:
        beta_theme = "dark"

    scoring_mode = (
        request.GET.get("scoring")
        or request.COOKIES.get("betsy_beta_scoring")
        or "both"
    ).lower().strip()
    if scoring_mode not in ("both", "sniper", "llm"):
        scoring_mode = "both"

    theme_meta = {
        "dark": {
            "id": "dark",
            "host": "beta1.gpt-bet.com",
            "badge": "BETA 1 · DARK",
            "name": "Obsidian Pro (Dark)",
            "desc": "High-contrast carbon & emerald mobile-first sportsbook terminal",
        },
        "medium": {
            "id": "medium",
            "host": "beta2.gpt-bet.com",
            "badge": "BETA 2 · MEDIUM",
            "name": "Slate Twilight (Medium)",
            "desc": "Balanced mid-tone slate & indigo desk palette for low eye strain",
        },
        "light": {
            "id": "light",
            "host": "beta3.gpt-bet.com",
            "badge": "BETA 3 · LIGHT",
            "name": "Daylight Editorial (Light)",
            "desc": "Crisp daylight cards & deep ink typography for outdoor mobile clarity",
        },
    }[beta_theme]

    return is_beta_host, beta_theme, scoring_mode, theme_meta


def user_role(request):
    """
    Exposes user role, permission flags, and beta redesign theme context to all Django templates.
    Roles: FREE, VIP, ADMIN. Default: VIP for regular users.
    User 'joe', staff, and superusers are ADMIN.
    """
    user = getattr(request, 'user', None)
    is_public_host = False
    try:
        host = request.get_host().lower()
        if host.startswith("public."):
            is_public_host = True
    except Exception:
        pass

    is_beta_host, beta_theme, beta_scoring_mode, beta_theme_meta = resolve_beta_theme_and_host(request)

    if not user or not user.is_authenticated:
        return {
            'user_role': 'FREE',
            'is_admin': False,
            'is_vip': False,
            'is_free': True,
            'is_public_paid': False,
            'is_public_host': is_public_host,
            'is_beta_host': is_beta_host,
            'beta_theme': beta_theme,
            'beta_scoring_mode': beta_scoring_mode,
            'beta_theme_meta': beta_theme_meta,
            'is_vip_preview': False,
            'is_free_preview': False,
            'is_public_paid_preview': False,
            'raw_is_admin': False,
        }

    is_joe = user.username.lower() == 'joe'
    default_role = 'ADMIN' if (user.is_superuser or user.is_staff or is_joe) else 'FREE'

    try:
        profile, _ = UserProfile.objects.get_or_create(
            user=user,
            defaults={'role': default_role}
        )
        if (is_joe or user.is_superuser or user.is_staff) and profile.role != 'ADMIN':
            profile.role = 'ADMIN'
            profile.save(update_fields=['role'])
        role_val = profile.role
    except Exception:
        role_val = default_role

    raw_is_admin = user.is_superuser or user.is_staff or is_joe or role_val == 'ADMIN'

    # Support preview=vip, preview=free, preview=public_paid URL query parameter or path segments for admins
    preview = (request.GET.get('preview') or request.GET.get('view') or '').lower()
    is_vip_preview = False
    is_free_preview = False
    is_public_paid_preview = False

    if raw_is_admin:
        if preview in ('public_paid', 'public', 'public-paid', 'free_paid', 'free-paid', 'freepaid') or '/public' in request.path:
            is_public_paid_preview = True
        elif preview == 'free' or '/free' in request.path:
            is_free_preview = True
        elif preview == 'vip' or '/vip' in request.path:
            is_vip_preview = True

    is_public_paid = (
        is_public_paid_preview
        or (role_val == 'PUBLIC_PAID' and not raw_is_admin)
    )

    effective_is_admin = raw_is_admin and not is_vip_preview and not is_free_preview and not is_public_paid_preview
    is_vip = ((role_val in ('VIP', 'ADMIN')) or raw_is_admin) and not is_free_preview and not is_public_paid
    is_free = ((role_val == 'FREE' and not raw_is_admin) or is_free_preview) and not is_public_paid

    query_params_vip = request.GET.copy()
    query_params_vip['preview'] = 'vip'
    if 'view' in query_params_vip:
        del query_params_vip['view']
    vip_preview_url = '?' + query_params_vip.urlencode()

    query_params_free = request.GET.copy()
    query_params_free['preview'] = 'free'
    if 'view' in query_params_free:
        del query_params_free['view']
    free_preview_url = '?' + query_params_free.urlencode()

    query_params_public = request.GET.copy()
    query_params_public['preview'] = 'public_paid'
    if 'view' in query_params_public:
        del query_params_public['view']
    public_paid_preview_url = '?' + query_params_public.urlencode()

    query_params_admin = request.GET.copy()
    query_params_admin['preview'] = 'admin'
    if 'view' in query_params_admin:
        del query_params_admin['view']
    exit_preview_url = '?' + query_params_admin.urlencode()

    return {
        'user_role': role_val,
        'raw_is_admin': raw_is_admin,
        'is_admin': effective_is_admin,
        'is_vip': is_vip,
        'is_free': is_free,
        'is_public_paid': is_public_paid,
        'is_public_host': is_public_host,
        'is_beta_host': is_beta_host,
        'beta_theme': beta_theme,
        'beta_scoring_mode': beta_scoring_mode,
        'beta_theme_meta': beta_theme_meta,
        'is_vip_preview': is_vip_preview,
        'is_free_preview': is_free_preview,
        'is_public_paid_preview': is_public_paid_preview,
        'vip_preview_url': vip_preview_url,
        'free_preview_url': free_preview_url,
        'public_paid_preview_url': public_paid_preview_url,
        'exit_vip_preview_url': exit_preview_url,
        'exit_preview_url': exit_preview_url,
    }
