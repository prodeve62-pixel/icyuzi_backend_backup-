from django.contrib import admin
from .models import Report


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ['id', 'reporter', 'reason', 'shop', 'product', 'status', 'created_at']
    list_filter = ['status', 'reason']
    search_fields = ['reporter__username', 'description']
    readonly_fields = ['reporter', 'shop', 'product', 'reason', 'description', 'created_at']
    fields = [
        'reporter', 'shop', 'product', 'reason', 'description',
        'status', 'admin_note', 'reviewed_by', 'reviewed_at', 'created_at',
    ]
