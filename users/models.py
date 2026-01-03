from django.db import models
from django.contrib.auth.models import AbstractUser

class User(AbstractUser):
    ROLE_CHOICES = (
        ('CUSTOMER', 'Customer'),
        ('VENDOR', 'Vendor'),
        ('ADMIN', 'Admin'),
    )
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default='CUSTOMER')
    phone_number = models.CharField(max_length=15, blank=True, null=True)
    is_verified = models.BooleanField(default=False)

    def __str__(self):
        return self.username

class VendorProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='vendor_profile')
    shop_name = models.CharField(max_length=100)  # English only per requirements
    profile_image = models.ImageField(upload_to='vendors/profiles/', blank=True, null=True)
    cover_image = models.ImageField(upload_to='vendors/covers/', blank=True, null=True)
    payment_phone = models.CharField(max_length=15)
    whatsapp_number = models.CharField(max_length=15, blank=True, null=True)  # For direct customer contact
    address = models.TextField()
    tin_number = models.CharField(max_length=20, blank=True, null=True)
    description_en = models.TextField(blank=True, default='')
    description_rw = models.TextField(blank=True, default='')
    is_approved = models.BooleanField(default=False)
    subscription_expiry = models.DateField(null=True, blank=True)
    
    # Category field
    category = models.ForeignKey('products.Category', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_shops')
    
    # Location fields
    province = models.ForeignKey('locations.Province', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_shops')
    district = models.ForeignKey('locations.District', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_shops')
    sector = models.ForeignKey('locations.Sector', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_shops')

    def __str__(self):
        return self.shop_name
