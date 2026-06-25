from django.db import models
from django.conf import settings
from django.utils import timezone
from users.models import VendorProfile
from orders.models import Order
import math


class DeliveryDriver(models.Model):
    """
    Delivery driver model for managing available drivers
    """
    STATUS_CHOICES = (
        ('AVAILABLE', 'Available'),
        ('ON_DELIVERY', 'On Delivery'),
        ('OFFLINE', 'Offline'),
    )

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='delivery_driver')
    phone_number = models.CharField(max_length=15)
    vehicle_type = models.CharField(max_length=50, default='Motorcycle')  # Motorcycle, Car, Van, etc.
    vehicle_plate = models.CharField(max_length=20, blank=True)
    # Registration details captured at sign-up. The two file fields hold
    # the National ID photo and the yellow vehicle log-book (carte jaune)
    # so admins can verify the driver before activating the account.
    address = models.TextField(blank=True, default='')
    national_id_image = models.ImageField(upload_to='drivers/id/', null=True, blank=True)
    vehicle_paper = models.FileField(upload_to='drivers/papers/', null=True, blank=True)
    # Admin approval gate — drivers cannot accept deliveries until an admin
    # reviews their submitted documents and flips this flag.
    is_approved = models.BooleanField(default=False)
    current_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='OFFLINE')
    
    # Current location
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    last_location_update = models.DateTimeField(null=True, blank=True)
    
    # Stats
    total_deliveries = models.PositiveIntegerField(default=0)
    average_rating = models.DecimalField(max_digits=3, decimal_places=2, default=5.00)
    
    # Availability flags — mirrors current_status for simple boolean queries
    is_online = models.BooleanField(default=False)      # True when not OFFLINE
    is_available = models.BooleanField(default=True)    # False while on a delivery

    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-is_active', 'current_status']

    def __str__(self):
        return f"{self.user.first_name} - {self.current_status}"

    def update_location(self, latitude, longitude):
        """Update driver's current location"""
        self.latitude = latitude
        self.longitude = longitude
        self.last_location_update = timezone.now()
        self.save()

    def get_distance_to(self, target_lat, target_lng):
        """Calculate distance using Haversine formula (in km)"""
        if not self.latitude or not self.longitude:
            return None
        
        return self.haversine(
            float(self.latitude),
            float(self.longitude),
            float(target_lat),
            float(target_lng)
        )

    @staticmethod
    def haversine(lat1, lon1, lat2, lon2):
        """
        Calculate the great circle distance between two points
        on the earth (specified in decimal degrees)
        Returns distance in km
        """
        # Convert decimal degrees to radians
        lat1_rad = math.radians(lat1)
        lon1_rad = math.radians(lon1)
        lat2_rad = math.radians(lat2)
        lon2_rad = math.radians(lon2)

        # Haversine formula
        dlat = lat2_rad - lat1_rad
        dlon = lon2_rad - lon1_rad
        a = math.sin(dlat / 2) ** 2 + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(dlon / 2) ** 2
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        
        # Radius of earth in kilometers
        r = 6371
        distance = r * c
        return distance


class DriverLocation(models.Model):
    """
    Historical location tracking for delivery drivers
    """
    driver = models.ForeignKey(DeliveryDriver, on_delete=models.CASCADE, related_name='location_history')
    latitude = models.DecimalField(max_digits=9, decimal_places=6)
    longitude = models.DecimalField(max_digits=9, decimal_places=6)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp']
        indexes = [
            models.Index(fields=['driver', '-timestamp']),
        ]

    def __str__(self):
        return f"{self.driver} at {self.timestamp}"


class Delivery(models.Model):
    """
    Delivery tracking model
    """
    STATUS_CHOICES = (
        ('REQUESTED', 'Requested'),
        ('ASSIGNED', 'Assigned'),
        ('PICKED_UP', 'Picked Up'),
        ('ON_THE_WAY', 'On the Way'),
        ('DELIVERED', 'Delivered'),
        ('CANCELLED', 'Cancelled'),
    )

    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name='delivery')
    vendor = models.ForeignKey(VendorProfile, on_delete=models.CASCADE, related_name='deliveries')
    
    # Driver assignment
    driver = models.ForeignKey(DeliveryDriver, on_delete=models.SET_NULL, null=True, blank=True, related_name='deliveries')
    assigned_at = models.DateTimeField(null=True, blank=True)
    
    # Delivery info
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='REQUESTED')
    pickup_address = models.TextField()  # Vendor shop address
    delivery_address = models.TextField()  # Customer delivery address
    
    # Location coordinates for pickup and delivery
    pickup_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    pickup_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    delivery_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    delivery_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    
    # Distance calculation (in km)
    estimated_distance = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    
    # Estimated times
    estimated_pickup_time = models.DateTimeField(null=True, blank=True)
    estimated_delivery_time = models.DateTimeField(null=True, blank=True)
    
    # Actual times
    picked_up_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    
    # Delivery cost (in RWF)
    delivery_cost = models.DecimalField(max_digits=10, decimal_places=2, default=1000)
    
    # Search radius used for this delivery (VIP tier dependent)
    search_radius_km = models.DecimalField(max_digits=5, decimal_places=2, default=5)
    
    # Created at
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['vendor', '-created_at']),
            models.Index(fields=['driver', 'status']),
            models.Index(fields=['order']),
        ]

    def __str__(self):
        return f"Delivery for Order {self.order.id} - {self.status}"

    def assign_driver(self, driver):
        """Assign a driver to this delivery.

        Marks the chosen driver busy (ON_DELIVERY / not available) so the
        vendor roster won't offer them for another order until this one is
        delivered. If this delivery already had a *different* driver (a
        reassignment), the previous driver is released back to AVAILABLE so
        they aren't stuck busy on a job they no longer hold.
        """
        previous = self.driver
        if previous and previous.pk != driver.pk:
            previous.current_status = 'AVAILABLE'
            previous.is_available = True
            previous.save(update_fields=['current_status', 'is_available'])

        self.driver = driver
        self.status = 'ASSIGNED'
        self.assigned_at = timezone.now()

        # Update driver status
        driver.current_status = 'ON_DELIVERY'
        driver.is_available = False
        driver.save()

        self.save()

    def update_status(self, new_status):
        """Update delivery status and set corresponding timestamps"""
        if new_status not in dict(self.STATUS_CHOICES):
            raise ValueError(f"Invalid status: {new_status}")
        
        self.status = new_status
        
        if new_status == 'PICKED_UP':
            self.picked_up_at = timezone.now()
        elif new_status == 'DELIVERED':
            self.delivered_at = timezone.now()
            # Free the driver so they can take another order again.
            if self.driver:
                self.driver.current_status = 'AVAILABLE'
                self.driver.is_available = True
                self.driver.total_deliveries += 1
                self.driver.save()
        elif new_status == 'CANCELLED':
            # Releasing a cancelled job frees the driver without counting it
            # as a completed delivery.
            if self.driver:
                self.driver.current_status = 'AVAILABLE'
                self.driver.is_available = True
                self.driver.save()

        self.save()

    def get_distance_to_driver(self):
        """Calculate current distance from pickup location to driver"""
        if not self.driver or not self.pickup_latitude or not self.pickup_longitude:
            return None
        
        return self.driver.get_distance_to(
            float(self.pickup_latitude),
            float(self.pickup_longitude)
        )


class DeliveryRating(models.Model):
    """
    Customer ratings for drivers after delivery
    """
    delivery = models.OneToOneField(Delivery, on_delete=models.CASCADE, related_name='rating')
    rating = models.PositiveIntegerField(choices=[(i, str(i)) for i in range(1, 6)])  # 1-5 stars
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Rating for {self.delivery} - {self.rating} stars"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        # Update driver's average rating
        if self.delivery.driver:
            ratings = DeliveryRating.objects.filter(
                delivery__driver=self.delivery.driver
            ).values_list('rating', flat=True)
            if ratings:
                avg_rating = sum(ratings) / len(ratings)
                self.delivery.driver.average_rating = round(avg_rating, 2)
                self.delivery.driver.save()
