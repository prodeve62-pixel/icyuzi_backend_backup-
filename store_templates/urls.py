from django.urls import path

from . import views

urlpatterns = [
    path('store-templates/', views.template_list, name='store-template-list'),
    path('shops/handle/<str:handle>/template/', views.shop_template_by_handle,
         name='shop-template-by-handle'),
    path('vendor/store-template/', views.vendor_store_template, name='vendor-store-template'),
    # `shops/` routes before `<slug>/`: "shops" is a reserved slug.
    path('admin/store-templates/shops/', views.admin_shop_list, name='admin-store-template-shops'),
    path('admin/store-templates/shops/<int:pk>/', views.admin_shop_template,
         name='admin-store-template-shop'),
    path('admin/store-templates/', views.admin_template_list, name='admin-store-templates'),
    path('admin/store-templates/<slug:slug>/', views.admin_template_detail,
         name='admin-store-template'),
]
