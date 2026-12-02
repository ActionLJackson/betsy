#!/usr/bin/env python3
import json
from pathlib import Path
from sports.models import UserProfile

BETSY_PICKS_VISIBILITY_OVERRIDE = None


def get_site_settings_path() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "site_settings.json"


def is_betsy_picks_visible() -> bool:
    """
    Returns True if the Betsy's Picks page is currently unhidden via Admin Tools.
    Defaults to False (hidden) until explicitly unhidden by an admin.
    """
    if BETSY_PICKS_VISIBILITY_OVERRIDE is not None:
        return bool(BETSY_PICKS_VISIBILITY_OVERRIDE)
    path = get_site_settings_path()
    if path.is_file():
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return bool(data.get("show_betsy_picks", False))
        except Exception:
            return False
    return False


def set_betsy_picks_visible(visible: bool, persist: bool = True) -> bool:
    """
    Updates the Betsy's Picks page visibility flag.
    """
    global BETSY_PICKS_VISIBILITY_OVERRIDE
    val = bool(visible)
    if not persist:
        BETSY_PICKS_VISIBILITY_OVERRIDE = val
        return val
    BETSY_PICKS_VISIBILITY_OVERRIDE = None
    path = get_site_settings_path()
    data = {}
    if path.is_file():
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    data["show_betsy_picks"] = val
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        BETSY_PICKS_VISIBILITY_OVERRIDE = val
    return val


def user_role(request):
    """
    Exposes user role and permission flags to all Django templates.
    Roles: FREE, VIP, ADMIN.
    Staff and superusers are ADMIN.
    """
    from sports.middleware import extract_request_hostname, resolve_canonical_base_url

    user = getattr(request, 'user', None)
    show_betsy_picks = is_betsy_picks_visible()
    is_public_host = False
    is_beta_host = False
    site_base_url = resolve_canonical_base_url(request)
    try:
        host = extract_request_hostname(request)
        if host.startswith("public"):
            is_public_host = True
        elif host.startswith("beta"):
            is_beta_host = True
    except Exception:
        pass

    header_search_query = (request.GET.get('q') or '').strip() if request else ''

    if not user or not user.is_authenticated:
        return {
            'user_role': 'FREE',
            'is_admin': False,
            'is_vip': False,
            'is_free': True,
            'is_public_paid': False,
            'scrub_books': True,
            'header_search_query': header_search_query,
            'is_public_host': is_public_host,
            'is_beta_host': is_beta_host,
            'site_base_url': site_base_url,
            'is_vip_preview': False,
            'is_free_preview': False,
            'is_public_paid_preview': False,
            'raw_is_admin': False,
            'is_effective_admin': False,
            'show_betsy_picks': show_betsy_picks,
        }

    default_role = 'ADMIN' if (user.is_superuser or user.is_staff) else 'FREE'

    try:
        profile, _ = UserProfile.objects.get_or_create(
            user=user,
            defaults={'role': default_role}
        )
        if (user.is_superuser or user.is_staff) and profile.role != 'ADMIN':
            profile.role = 'ADMIN'
            profile.save(update_fields=['role'])
        role_val = profile.role
    except Exception:
        role_val = default_role

    raw_is_admin = user.is_superuser or user.is_staff or role_val == 'ADMIN'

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

    is_effective_admin = bool(
        raw_is_admin and not is_vip_preview and not is_free_preview and not is_public_paid_preview
    )

    # Check if this request is under public-paid state:
    # Requires PUBLIC_PAID user role or an admin explicitly previewing public-paid.
    is_public_paid = (
        is_public_paid_preview
        or (role_val == 'PUBLIC_PAID' and not raw_is_admin)
    )

    # If admin is previewing VIP, Free, or Public-Paid view, effective_is_admin for template rendering is False
    effective_is_admin = raw_is_admin and not is_vip_preview and not is_free_preview and not is_public_paid_preview
    is_vip = ((role_val in ('VIP', 'ADMIN')) or raw_is_admin) and not is_free_preview and not is_public_paid
    is_free = ((role_val == 'FREE' and not raw_is_admin) or is_free_preview) and not is_public_paid

    # Build URLs that preserve existing GET parameters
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
        'is_effective_admin': is_effective_admin,
        'is_vip': is_vip,
        'is_free': is_free,
        'is_public_paid': is_public_paid,
        'scrub_books': bool((not is_vip) or is_public_paid or is_free),
        'header_search_query': header_search_query,
        'is_public_host': is_public_host,
        'is_beta_host': is_beta_host,
        'site_base_url': site_base_url,
        'is_vip_preview': is_vip_preview,
        'is_free_preview': is_free_preview,
        'is_public_paid_preview': is_public_paid_preview,
        'vip_preview_url': vip_preview_url,
        'free_preview_url': free_preview_url,
        'public_paid_preview_url': public_paid_preview_url,
        'exit_vip_preview_url': exit_preview_url,
        'exit_preview_url': exit_preview_url,
        'show_betsy_picks': show_betsy_picks,
    }
