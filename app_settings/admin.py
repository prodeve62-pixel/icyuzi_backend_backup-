from django.contrib import admin
from .models import PlatformSettings


@admin.register(PlatformSettings)
class PlatformSettingsAdmin(admin.ModelAdmin):
    list_display = ('app_version', 'android_apk_url', 'maintenance_mode', 'updated_at')
    list_filter = ('maintenance_mode',)
    # Stamped by PlatformSettings.set_maintenance() when the switch is flipped
    # from the dashboard — editing them by hand here would only desync them.
    readonly_fields = ('maintenance_started_at', 'maintenance_updated_by', 'updated_at')

    def has_add_permission(self, request):
        # Prevent creating a second row from the admin UI.
        return not PlatformSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
