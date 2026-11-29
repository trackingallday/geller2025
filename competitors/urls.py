from django.urls import path

from . import staff_api_views as staff
from . import views

app_name = 'competitors'

urlpatterns = [
    path('api/import/', views.import_product, name='import_product'),
    path('api/import/status/', views.import_status, name='import_status'),
    # The admin app screen.
    path('api/options/', staff.options, name='options'),
    path('api/products/', staff.product_list, name='product_list'),
    path('api/products/<int:product_id>/', staff.product_detail, name='product_detail'),
    path('api/products/<int:product_id>/sync-geller-ai/', staff.product_sync_geller_ai,
         name='product_sync_geller_ai'),
    path('api/products/<int:product_id>/documents/', staff.document_create, name='document_create'),
    path('api/documents/<int:document_id>/', staff.document_detail, name='document_detail'),
    path('api/documents/<int:document_id>/download/', staff.document_download,
         name='document_download'),
    path('api/brands/<int:brand_id>/', staff.brand_detail, name='brand_detail'),
    # One-time move of the non-Geller products (2026-11-29).
    path('api/move-products/', staff.move_products, name='move_products'),
    path('api/move-products/backup/', staff.move_products_backup, name='move_products_backup'),
]
