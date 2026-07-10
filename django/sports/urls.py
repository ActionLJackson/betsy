#!/usr/bin/env python3
from django.urls import path
from . import views

urlpatterns = [
    path('', views.board, name='board'),
    path('vsin/', views.vsin_picks, name='vsin_picks'),
    path('sides/', views.my_view_list, name='my_view_list'),
    path('total/', views.my_view_list_total, name='my_view_list_total'),
    path('ten/', views.my_view_tennis, name='my_view_tennis'),
    path('api/consensus/', views.update_consensus, name='consensus_update'),
]
