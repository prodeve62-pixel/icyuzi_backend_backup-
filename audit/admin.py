from django.contrib import admin

from .models import ActivityLog


@admin.register(ActivityLog)
class ActivityLogAdmin(admin.ModelAdmin):
    """Read-only view of the audit trail inside the Django admin panel."""
    list_display = ('created_at', 'actor_label', 'actor_role', 'action',
                    'model_label', 'object_pk', 'object_repr')
    list_filter = ('action', 'model_label', 'actor_role', 'created_at')
    search_fields = ('actor_label', 'object_repr', 'object_pk', 'model_label')
    date_hierarchy = 'created_at'
    ordering = ('-created_at',)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        # Allow superusers to prune old logs, but nobody can edit them.
        return request.user.is_superuser
