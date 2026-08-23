from django.contrib import admin
from .models import PlatformSettings, TeamMember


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


@admin.register(TeamMember)
class TeamMemberAdmin(admin.ModelAdmin):
    list_display = ('order', 'name', 'role_en', 'is_active', 'updated_at')
    list_display_links = ('name',)
    list_editable = ('order', 'is_active')
    list_filter = ('is_active',)
    search_fields = ('name', 'role_en', 'role_rw')
    readonly_fields = ('created_at', 'updated_at')
