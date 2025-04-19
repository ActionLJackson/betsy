from django.shortcuts import render
from .models import MyView

def my_view_list(request):
    data = MyView.objects.all()
    return render(request, 'sports/table.html', {'data': data})

