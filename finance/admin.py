from django.contrib import admin

from .models import BusinessExpense


@admin.register(BusinessExpense)
class BusinessExpenseAdmin(admin.ModelAdmin):
    list_display = ('date_incurred', 'title', 'category', 'amount', 'currency', 'is_recurring', 'created_by')
    list_filter = ('category', 'currency', 'is_recurring', 'date_incurred')
    search_fields = ('title', 'notes')
    date_hierarchy = 'date_incurred'
    readonly_fields = ('created_by', 'created_at', 'updated_at')

    def save_model(self, request, obj, form, change):
        if not obj.pk:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)
