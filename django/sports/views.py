from django.shortcuts import render
from .models import MyView, MyViewTotal

def my_view_list(request):
    data = MyView.objects.all()
    return render(request, 'sports/table.html', {'data': data})

def my_view_list_total(request):
    data = MyViewTotal.objects.all()
    return render(request, 'sports/table_total.html', {'data': data})