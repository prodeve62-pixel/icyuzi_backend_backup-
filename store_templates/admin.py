from django.contrib import admin

from .models import ShopTemplateAssignment, StoreTemplate


@admin.register(StoreTemplate)
class StoreTemplateAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug', 'is_active', 'is_default', 'is_premium', 'sort_order', 'updated_at')
    list_editable = ('is_active', 'is_premium', 'sort_order')
    search_fields = ('name', 'slug')
    ordering = ('sort_order', 'name')


@admin.register(ShopTemplateAssignment)
class ShopTemplateAssignmentAdmin(admin.ModelAdmin):
    list_display = ('shop', 'template', 'is_locked', 'assigned_by', 'updated_at')
    list_filter = ('template', 'is_locked')
    search_fields = ('shop__shop_name', 'shop__handle', 'shop__user__email')
    raw_id_fields = ('shop', 'assigned_by')
