from django.urls import path
from . import application_views
from .admin_views import (
    admin_agent_list, admin_agent_detail, admin_agent_payout,
    admin_agent_vendors, admin_agent_territories, admin_agent_payouts,
    admin_vendor_list, admin_grant_trial,
)
from .storage_views import StorageStatsView, StorageMigrateView, StorageAuditView
from .backup_views import (
    BackupTablesView, BackupExportView, BackupExportAllView, BackupImportView,
    BackupImportStatusView,
)
from notifications.email_broadcast import BroadcastEmailView
from delivery.views import AdminDriverListView, AdminDriverStatusView
from orders.admin_views import AdminOrderListView, admin_order_status_update

urlpatterns = [
    # Field Agent management
    path('agents/', admin_agent_list, name='admin_agent_list'),
    path('agents/<int:agent_id>/', admin_agent_detail, name='admin_agent_detail'),
    path('agents/<int:agent_id>/payout/', admin_agent_payout, name='admin_agent_payout'),

    # Agent sub-resource detail pages
    path('agents/<int:agent_id>/vendors/', admin_agent_vendors, name='admin_agent_vendors'),
    path('agents/<int:agent_id>/territories/', admin_agent_territories, name='admin_agent_territories'),
    path('agents/<int:agent_id>/payouts/', admin_agent_payouts, name='admin_agent_payouts'),

    # Vendor listing (with ?status=inactive filter for trial dropdown)
    path('vendors/', admin_vendor_list, name='admin_vendor_list'),

    # Free trial grant
    path('subscriptions/grant-trial/', admin_grant_trial, name='admin_grant_trial'),

    # Driver management
    path('drivers/', AdminDriverListView.as_view(), name='admin_driver_list'),
    path('drivers/<int:pk>/status/', AdminDriverStatusView.as_view(), name='admin_driver_status'),

    # Order management
    path('orders/', AdminOrderListView.as_view(), name='admin_order_list'),
    path('orders/<int:pk>/status/', admin_order_status_update, name='admin_order_status'),

    # Storage migration — Cloudinary → Cloudflare R2
    path('storage/stats/', StorageStatsView.as_view(), name='admin_storage_stats'),
    path('storage/migrate/', StorageMigrateView.as_view(), name='admin_storage_migrate'),
    path('storage/audit/', StorageAuditView.as_view(), name='admin_storage_audit'),

    # Database backup — CSV export / restore (superuser only)
    path('backup/tables/', BackupTablesView.as_view(), name='admin_backup_tables'),
    path('backup/export/', BackupExportView.as_view(), name='admin_backup_export'),
    path('backup/export-all/', BackupExportAllView.as_view(), name='admin_backup_export_all'),
    path('backup/import/', BackupImportView.as_view(), name='admin_backup_import'),
    path('backup/import/<str:job_id>/', BackupImportStatusView.as_view(),
         name='admin_backup_import_status'),

    # Email broadcast campaigns
    path('broadcast/email/', BroadcastEmailView.as_view(), name='admin_broadcast_email'),

    # Agent application management
    path('agent-applications/', application_views.application_list, name='admin-application-list'),
    path('agent-applications/export/', application_views.export_applications_csv, name='admin-application-export'),
    path('agent-applications/<int:pk>/', application_views.application_detail, name='admin-application-detail'),
    path('agent-applications/<int:pk>/status/', application_views.update_application_status, name='admin-application-status'),
    path('agent-applications/<int:pk>/activate/', application_views.activate_agent, name='admin-application-activate'),
]
