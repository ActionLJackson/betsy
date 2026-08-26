#!/usr/bin/env python3
from sports.models import UserProfile


def user_role(request):
    """
    Exposes user role and permission flags to all Django templates.
    Roles: FREE, VIP, ADMIN. Default: VIP for regular users.
    User 'joe', staff, and superusers are ADMIN.
    """
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return {
            'user_role': 'FREE',
            'is_admin': False,
            'is_vip': False,
            'is_free': True,
            'is_vip_preview': False,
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

    # Support preview=vip or preview=free URL query parameter or path segments for admins
    preview = (request.GET.get('preview') or request.GET.get('view') or '').lower()
    is_vip_preview = False
    is_free_preview = False

    if raw_is_admin:
        if preview == 'free' or '/free' in request.path:
            is_free_preview = True
        elif preview == 'vip' or '/vip' in request.path:
            is_vip_preview = True

    # If admin is previewing VIP or Free view, effective_is_admin for template rendering is False
    effective_is_admin = raw_is_admin and not is_vip_preview and not is_free_preview
    is_vip = ((role_val in ('VIP', 'ADMIN')) or raw_is_admin) and not is_free_preview
    is_free = (role_val == 'FREE' and not raw_is_admin) or is_free_preview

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
        'is_vip_preview': is_vip_preview,
        'is_free_preview': is_free_preview,
        'vip_preview_url': vip_preview_url,
        'free_preview_url': free_preview_url,
        'exit_vip_preview_url': exit_preview_url,
        'exit_preview_url': exit_preview_url,
    }
