#!/usr/bin/env python3
"""
URL configuration for myproject project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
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
from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView
from django.http import HttpResponse

from sports import views as sports_views

urlpatterns = [
    path('', RedirectView.as_view(pattern_name='board', permanent=False)),
    path('signup/', sports_views.signup, name='signup'),
    path('forgot-password/', sports_views.forgot_password, name='forgot_password'),
    path('reset-password/', sports_views.reset_password, name='reset_password'),
    path('favicon.ico', lambda request: HttpResponse(status=204)),
    path('admin/', admin.site.urls),
    path('accounts/signup/', sports_views.signup),
    path('accounts/forgot-password/', sports_views.forgot_password),
    path('accounts/reset-password/', sports_views.reset_password),
    path('accounts/', include('django.contrib.auth.urls')),
    path('betsy/', include('sports.urls')),
]
