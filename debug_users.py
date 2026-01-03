import os
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from django.contrib.auth import get_user_model
from users.models import VendorProfile

User = get_user_model()

print(f"{'Username':<20} | {'Email':<30} | {'Role':<10} | {'Has Profile?'}")
print("-" * 80)

for u in User.objects.all():
    has_profile = "No"
    if u.role == 'VENDOR':
        try:
            if u.vendor_profile:
                has_profile = "Yes"
        except VendorProfile.DoesNotExist:
            has_profile = "MISSING!"
            
    print(f"{u.username:<20} | {u.email:<30} | {u.role:<10} | {has_profile}")
