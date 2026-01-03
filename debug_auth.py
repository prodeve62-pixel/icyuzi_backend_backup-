import os
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from django.contrib.auth import get_user_model, authenticate
User = get_user_model()

print("--- EXISTING USERS ---")
for u in User.objects.all():
    print(f"ID: {u.id} | Username: {u.username} | Email: {u.email} | Role: {u.role}")

print("\n--- TEST AUTHENTICATION ---")
# Replace these with the credentials you are testing
email = "elie@example.com" # Example
password = "password"

user = authenticate(username=email, password=password)
if user:
    print(f"SUCCESS: Authenticated as {user.username}")
else:
    print(f"FAILURE: Could not authenticate {email}")
