from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework import status
from django.contrib.auth import get_user_model
from products.models import Category, Product
from orders.models import Order

User = get_user_model()

class MarketplaceTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        
        # Create Vendor
        self.vendor = User.objects.create_user(username='vendor', password='password', role='VENDOR')
        
        # Create Customer
        self.customer = User.objects.create_user(username='customer', password='password', role='CUSTOMER')
        
        # Create Category
        self.category = Category.objects.create(name_en='Electronics', name_rw='Ibyuma', slug='electronics')

    def test_full_flow(self):
        # 1. Vendor Login
        response = self.client.post(reverse('token_obtain_pair'), {'username': 'vendor', 'password': 'password'})
        vendor_token = response.data['access']
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + vendor_token)

        # 2. Vendor creates Product
        product_data = {
            'category': self.category.id,
            'name': 'Smartphone',
            'description': 'A smart phone',
            'price': '100000.00',
            'stock': 10,
            # Image is required by model but for test we can mock or skip if blank=True (it's not blank=True), 
            # so we need to mock file upload but let's see if we can get away with a simple file mock.
            # Actually for simplicity let's rely on MultiPartParser handling in view, 
            # but testing image upload is tricky without a real file.
            # Let's adjust Product model to make image optional or use SimpleUploadedFile
        }
        # Generate valid image
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        image_file = BytesIO()
        image = Image.new('RGB', (100, 100), 'white')
        image.save(image_file, 'JPEG')
        image_file.seek(0)
        
        image = SimpleUploadedFile("test.jpg", image_file.read(), content_type="image/jpeg")
        product_data['image'] = image
        
        response = self.client.post('/api/products/', product_data, format='multipart')
        if response.status_code != status.HTTP_201_CREATED:
            print(response.data)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        product_id = response.data['id']
        
        # 3. Customer Login
        self.client.credentials() # Clear vendor
        response = self.client.post(reverse('token_obtain_pair'), {'username': 'customer', 'password': 'password'})
        customer_token = response.data['access']
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + customer_token)
        
        # 4. Customer creates Order
        order_data = {
            'items': [
                {'product_id': product_id, 'quantity': 2}
            ]
        }
        response = self.client.post('/api/orders/', order_data, format='json')
        if response.status_code != status.HTTP_201_CREATED:
            print("Order Error:", response.data)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(float(response.data['total_amount']), 200000.00)
        self.assertEqual(Order.objects.count(), 1)
