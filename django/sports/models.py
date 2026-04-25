#!/usr/bin/env python3
from django.db import models

class MyView(models.Model):
    date = models.DateField(max_length=100)
    away_team = models.CharField(max_length=100)
    home_team = models.CharField(max_length=100)
    cash = models.IntegerField()
    tickets = models.IntegerField()
    diff = models.IntegerField()
    cash_dk = models.IntegerField()
    tickets_dk = models.IntegerField()
    diff_dk = models.IntegerField()
    cash_circa = models.IntegerField()
    tickets_circa = models.IntegerField()
    diff_circa = models.IntegerField() 
    diff_all = models.IntegerField() 
    
    
    class Meta:
        managed = False  # No migrations will be created for this model
        db_table = 'main_view'  # Name of your PostgreSQL view
        app_label = 'sports'    


class MyViewTotal(models.Model):
    date = models.DateField(max_length=100)
    away_team = models.CharField(max_length=100)
    home_team = models.CharField(max_length=100)
    cash_t = models.IntegerField()
    tickets_t = models.IntegerField()
    diff_t = models.IntegerField()
    cash_dk_t = models.IntegerField()
    tickets_dk_t = models.IntegerField()
    diff_dk_t = models.IntegerField()
    cash_circa_t = models.IntegerField()
    tickets_circa_t = models.IntegerField()
    diff_circa_t = models.IntegerField() 
    diff_all_t = models.IntegerField() 
    class Meta:
        managed = False  # No migrations will be created for this model
        db_table = 'main_view_total'  # Name of your PostgreSQL view
        app_label = 'sports'    


class MyViewTennis(models.Model):
    date = models.DateField(max_length=100)
    away_team = models.CharField(max_length=100)
    home_team = models.CharField(max_length=100)
    cash = models.IntegerField()
    tickets = models.IntegerField()
    diff = models.IntegerField()
    
    class Meta:
        managed = False  # No migrations will be created for this model
        db_table = 'tennis_view'  # Name of your PostgreSQL view
        app_label = 'sports'    