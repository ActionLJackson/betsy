#!/usr/bin/env python3
from django.shortcuts import render
from .models import MyView, MyViewTotal, MyViewTennis
from datetime import datetime

today_ = datetime.now()
strdate = today_.strftime("%Y-%m-%d")

def my_view_list(request):
    data = MyView.objects.all()
    return render(request, 'sports/table.html', {'data': data})

def my_view_list_total(request):
    data = MyViewTotal.objects.all()
    return render(request, 'sports/table_total.html', {'data': data})

def my_view_tennis(request):
    data = MyViewTennis.objects.all()
    return render(request, "sports/tennis-" + strdate + ".html", {'data': data})