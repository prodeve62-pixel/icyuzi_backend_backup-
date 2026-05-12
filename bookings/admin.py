from django.contrib import admin

from .models import ServiceBooking


@admin.register(ServiceBooking)
class ServiceBookingAdmin(admin.ModelAdmin):
    list_display = (
        'id', 'product', 'contact_name_display', 'vendor', 'status', 'source',
        'service_date', 'package_name', 'created_at',
    )
    list_filter = ('status', 'source', 'service_date', 'created_at')
    search_fields = (
        'id', 'product__name_en', 'product__name_rw',
        'guest_name', 'guest_email', 'guest_phone',
        'customer__username', 'customer__email',
        'vendor__username', 'vendor__email',
    )
    readonly_fields = (
        'vendor', 'customer', 'created_at', 'updated_at',
        'confirmed_at', 'completed_at', 'cancelled_at',
    )
    fieldsets = (
        ('Service & customer', {
            'fields': ('product', 'customer', 'vendor',
                       'guest_name', 'guest_email', 'guest_phone'),
        }),
        ('Booking details', {
            'fields': ('package_name', 'package_price', 'service_date',
                       'service_time', 'duration_hours', 'service_location',
                       'requirements'),
        }),
        ('Status & lifecycle', {
            'fields': ('status', 'source', 'vendor_response', 'cancellation_reason',
                       'created_at', 'updated_at',
                       'confirmed_at', 'completed_at', 'cancelled_at'),
        }),
    )
    actions = ['mark_confirmed', 'mark_rejected', 'mark_completed', 'mark_cancelled']

    def contact_name_display(self, obj):
        return obj.contact_name
    contact_name_display.short_description = 'Booked by'

    def mark_confirmed(self, request, queryset):
        n = 0
        for booking in queryset.filter(status=ServiceBooking.STATUS_PENDING):
            booking.confirm()
            n += 1
        self.message_user(request, f'{n} booking(s) confirmed.')
    mark_confirmed.short_description = 'Mark selected as CONFIRMED'

    def mark_rejected(self, request, queryset):
        n = 0
        for booking in queryset.filter(status=ServiceBooking.STATUS_PENDING):
            booking.reject()
            n += 1
        self.message_user(request, f'{n} booking(s) rejected.')
    mark_rejected.short_description = 'Mark selected as REJECTED'

    def mark_completed(self, request, queryset):
        n = 0
        for booking in queryset.filter(status__in=(ServiceBooking.STATUS_CONFIRMED, ServiceBooking.STATUS_IN_PROGRESS)):
            booking.mark_complete()
            n += 1
        self.message_user(request, f'{n} booking(s) completed.')
    mark_completed.short_description = 'Mark selected as COMPLETED'

    def mark_cancelled(self, request, queryset):
        n = 0
        for booking in queryset.exclude(status__in=(ServiceBooking.STATUS_COMPLETED, ServiceBooking.STATUS_CANCELLED)):
            booking.cancel()
            n += 1
        self.message_user(request, f'{n} booking(s) cancelled.')
    mark_cancelled.short_description = 'Mark selected as CANCELLED'
