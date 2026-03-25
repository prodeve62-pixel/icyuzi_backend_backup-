from django.contrib import admin
from .models import PlatformSettings


@admin.register(PlatformSettings)
class PlatformSettingsAdmin(admin.ModelAdmin):
    list_display = ('app_version', 'android_apk_url', 'updated_at')
    readonly_fields = ('updated_at',)

    def has_add_permission(self, request):
        # Prevent creating a second row from the admin UI.
        return not PlatformSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
