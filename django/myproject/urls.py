#!/usr/bin/env python3
"""
URL configuration for myproject project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
import os
from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView
from django.http import FileResponse, Http404
from django.conf import settings

from sports import views as sports_views
from sports import mobile_proto
from sports import autobetting


def serve_static_icon(filename, content_type='image/png'):
    filepath = os.path.join(settings.BASE_DIR, 'sports', 'static', 'sports', filename)
    if os.path.exists(filepath):
        return FileResponse(open(filepath, 'rb'), content_type=content_type)
    raise Http404()


urlpatterns = [
    path('', sports_views.root_redirect, name='root'),
    path('mobile/', mobile_proto.mobile_prototype, name='root_mobile_prototype'),
    path('betsy-picks/', RedirectView.as_view(pattern_name='betsy_picks', permanent=False)),
    path('betsys-picks/', RedirectView.as_view(pattern_name='betsy_picks', permanent=False)),
    path('picks/', RedirectView.as_view(pattern_name='betsy_picks', permanent=False)),
    path('signup/', sports_views.signup, name='signup'),
    path('forgot-password/', sports_views.forgot_password, name='forgot_password'),
    path('reset-password/', sports_views.reset_password, name='reset_password'),
    
    # Root icon and web app endpoints
    path('favicon.ico', lambda r: serve_static_icon('favicon.ico', 'image/x-icon')),
    path('apple-touch-icon.png', lambda r: serve_static_icon('apple-touch-icon.png', 'image/png')),
    path('apple-touch-icon-precomposed.png', lambda r: serve_static_icon('apple-touch-icon-precomposed.png', 'image/png')),
    path('apple-touch-icon-120x120.png', lambda r: serve_static_icon('apple-touch-icon.png', 'image/png')),
    path('apple-touch-icon-120x120-precomposed.png', lambda r: serve_static_icon('apple-touch-icon-precomposed.png', 'image/png')),
    path('apple-touch-icon-152x152.png', lambda r: serve_static_icon('apple-touch-icon.png', 'image/png')),
    path('apple-touch-icon-152x152-precomposed.png', lambda r: serve_static_icon('apple-touch-icon-precomposed.png', 'image/png')),
    path('apple-touch-icon-180x180.png', lambda r: serve_static_icon('apple-touch-icon.png', 'image/png')),
    path('apple-touch-icon-180x180-precomposed.png', lambda r: serve_static_icon('apple-touch-icon-precomposed.png', 'image/png')),
    path('icon.svg', lambda r: serve_static_icon('icon.svg', 'image/svg+xml')),
    path('site.webmanifest', lambda r: serve_static_icon('site.webmanifest', 'application/manifest+json')),
    path('manifest.json', lambda r: serve_static_icon('site.webmanifest', 'application/manifest+json')),

    path('admin/', admin.site.urls),
    path('accounts/login/', sports_views.BetsyLoginView.as_view(), name='login'),
    path('accounts/signup/', sports_views.signup),
    path('accounts/forgot-password/', sports_views.forgot_password),
    path('accounts/reset-password/', sports_views.reset_password),
    path('accounts/settings/', autobetting.user_settings_view),
    path('settings/', autobetting.user_settings_view, name='root_user_settings'),
    path('settings/autobetting/', autobetting.user_autobetting_settings_view, name='root_user_autobetting_settings'),
    path('accounts/', include('django.contrib.auth.urls')),
    path('betsy/', include('sports.urls')),
    path('api/board/autocomplete/', sports_views.board_autocomplete_api, name='root_board_autocomplete_api'),
    path('api/ops/status/', sports_views.ops_health_summary, name='root_ops_health_summary'),
]
