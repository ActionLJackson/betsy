from django.urls import path
from . import views

urlpatterns = [
    path('', views.my_view_list, name='my_view_list'),
    path('total/', views.my_view_list_total, name='my_view_list_total'),
]
