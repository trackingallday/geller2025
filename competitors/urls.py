from django.urls import path

from . import views

app_name = 'competitors'

urlpatterns = [
    path('api/import/', views.import_product, name='import_product'),
    path('api/import/status/', views.import_status, name='import_status'),
]
