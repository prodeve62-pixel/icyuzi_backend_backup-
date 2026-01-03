from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import User, VendorProfile

class VendorProfileInline(admin.StackedInline):
    model = VendorProfile
    can_delete = False
    verbose_name_plural = 'Vendor Profile'

class CustomUserAdmin(UserAdmin):
    inlines = (VendorProfileInline,)
    list_display = ('username', 'email', 'role', 'is_verified', 'is_staff')
    list_filter = ('role', 'is_verified', 'is_staff')

admin.site.register(User, CustomUserAdmin)
admin.site.register(VendorProfile)
