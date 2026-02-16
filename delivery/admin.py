from django.contrib import admin
from .models import DeliveryDriver, DriverLocation, Delivery, DeliveryRating


@admin.register(DeliveryDriver)
class DeliveryDriverAdmin(admin.ModelAdmin):
    list_display = ['user', 'phone_number', 'vehicle_type', 'current_status', 'total_deliveries', 'average_rating', 'is_active']
    list_filter = ['current_status', 'is_active', 'vehicle_type']
    search_fields = ['user__first_name', 'user__last_name', 'phone_number', 'vehicle_plate']
    readonly_fields = ['total_deliveries', 'average_rating', 'last_location_update']
    fieldsets = (
        ('User Information', {
            'fields': ('user', 'phone_number')
        }),
        ('Vehicle Information', {
            'fields': ('vehicle_type', 'vehicle_plate')
        }),
        ('Location & Status', {
            'fields': ('current_status', 'latitude', 'longitude', 'last_location_update')
        }),
        ('Statistics', {
            'fields': ('total_deliveries', 'average_rating', 'is_active')
        }),
    )


@admin.register(DriverLocation)
class DriverLocationAdmin(admin.ModelAdmin):
    list_display = ['driver', 'latitude', 'longitude', 'timestamp']
    list_filter = ['driver', 'timestamp']
    readonly_fields = ['timestamp']
    date_hierarchy = 'timestamp'


@admin.register(Delivery)
class DeliveryAdmin(admin.ModelAdmin):
    list_display = ['id', 'order', 'vendor', 'driver', 'status', 'delivery_cost', 'created_at']
    list_filter = ['status', 'created_at', 'vendor']
    search_fields = ['order__id', 'vendor__shop_name', 'driver__user__first_name']
    readonly_fields = ['assigned_at', 'picked_up_at', 'delivered_at', 'created_at', 'updated_at']
    fieldsets = (
        ('Order Information', {
            'fields': ('order', 'vendor')
        }),
        ('Driver Assignment', {
            'fields': ('driver', 'assigned_at')
        }),
        ('Addresses', {
            'fields': ('pickup_address', 'delivery_address')
        }),
        ('Location Coordinates', {
            'fields': (
                'pickup_latitude', 'pickup_longitude',
                'delivery_latitude', 'delivery_longitude'
            )
        }),
        ('Delivery Tracking', {
            'fields': (
                'status', 'estimated_distance', 'search_radius_km',
                'estimated_pickup_time', 'estimated_delivery_time',
                'picked_up_at', 'delivered_at'
            )
        }),
        ('Cost', {
            'fields': ('delivery_cost',)
        }),
        ('Timestamps', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )


@admin.register(DeliveryRating)
class DeliveryRatingAdmin(admin.ModelAdmin):
    list_display = ['delivery', 'rating', 'created_at']
    list_filter = ['rating', 'created_at']
    search_fields = ['delivery__order__id', 'delivery__driver__user__first_name']
    readonly_fields = ['created_at']
