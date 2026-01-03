#!/usr/bin/env python
"""Debug script to test product creation"""
import os
import django
import json

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from django.test import Client
from django.contrib.auth import get_user_model
from products.models import Category, Product
from rest_framework_simplejwt.tokens import RefreshToken

User = get_user_model()

# Clean up
User.objects.filter(username='testvendor').delete()

# Create a test vendor
vendor = User.objects.create_user(
    username='testvendor',
    email='vendor@test.com',
    password='testpass123',
    role='VENDOR'
)
print(f"✓ Created vendor: {vendor.username} (role: {vendor.role})")

# Get token
refresh = RefreshToken.for_user(vendor)
access_token = str(refresh.access_token)
print(f"✓ Generated token: {access_token[:20]}...")

# Get or create a category
category, created = Category.objects.get_or_create(
    slug='test-category',
    defaults={
        'name_en': 'Test Category',
        'name_rw': 'Icyo Cyigirwa Cy\'Igenga'
    }
)
print(f"✓ Category: {category.name_en} (ID: {category.id})")

# Test via Django test client
client = Client()

# Test 1: Create product with required fields
print("\n--- Test 1: Create Product ---")
product_data = {
    'name_en': 'Test Product',
    'name_rw': 'Ibicuruzwa By\'Igenga',
    'description_en': 'A test product',
    'description_rw': 'Ibicuruzwa by\'igenga',
    'price': '50000.00',
    'stock': '10',
    'category': str(category.id),
    'is_active': 'true'
}

response = client.post(
    '/api/products/',
    data=product_data,
    HTTP_AUTHORIZATION=f'Bearer {access_token}',
    HTTP_CONTENT_TYPE='application/x-www-form-urlencoded'
)

print(f"Status Code: {response.status_code}")
print(f"Response: {response.json()}")

# Check if product was created
products = Product.objects.filter(vendor=vendor)
print(f"\nProducts for vendor: {products.count()}")
for p in products:
    print(f"  - {p.name_en} (ID: {p.id})")
