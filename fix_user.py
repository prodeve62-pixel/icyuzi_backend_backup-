import os
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from django.contrib.auth import get_user_model
from users.models import VendorProfile

User = get_user_model()

# Fix elie_nizeyimana
user = User.objects.filter(username='elie_nizeyimana').first()
if user:
    print(f"Updating {user.username} to VENDOR")
    user.role = 'VENDOR'
    user.save()
    
    # Create profile if missing
    if not hasattr(user, 'vendor_profile'):
        VendorProfile.objects.create(
            user=user,
            shop_name="Elie's Shop",
            payment_phone="0780000000",
            address="Kigali",
            description="Auto-generated profile"
        )
        print("Created Vendor Profile")
    else:
        print("Vendor Profile already exists")

# Check bybiringiro
user2 = User.objects.filter(username='bybiringiro').first()
if user2:
    print(f"User {user2.username} also exists with role {user2.role}")
