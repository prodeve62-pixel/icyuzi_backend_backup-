from django.contrib import admin

from .models import SupportTicket, SupportTicketMessage, SupportTicketRating


class SupportTicketMessageInline(admin.TabularInline):
    model = SupportTicketMessage
    extra = 0
    readonly_fields = ('created_at',)


@admin.register(SupportTicket)
class SupportTicketAdmin(admin.ModelAdmin):
    list_display = ('id', 'subject', 'status', 'priority', 'category', 'user', 'assigned_to', 'created_at')
    list_filter = ('status', 'priority', 'category')
    search_fields = ('subject', 'guest_email', 'user__username', 'user__email')
    inlines = [SupportTicketMessageInline]


@admin.register(SupportTicketRating)
class SupportTicketRatingAdmin(admin.ModelAdmin):
    list_display = ('ticket', 'score', 'created_at')
