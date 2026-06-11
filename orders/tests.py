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


class OrderListEndpointTests(TestCase):
    """
    Regression tests for the Flutter "My Orders" 500.

    The mobile app fetches GET /api/orders/?vendor=me for the vendor
    tab and GET /api/orders/ for the customer tab. Both must return
    JSON 200 with a list (paginated envelope or bare list), never an
    HTML 500, including when the user has no orders or when the cart
    contains a guest order whose `customer` FK is null.
    """

    def setUp(self):
        self.client = APIClient()
        self.vendor = User.objects.create_user(
            username='v1', password='pw', role='VENDOR', email='v1@example.com'
        )
        self.customer = User.objects.create_user(
            username='c1', password='pw', role='CUSTOMER', email='c1@example.com'
        )
        self.category = Category.objects.create(
            name_en='Cat', name_rw='Cat', slug='cat-list'
        )

    def _auth(self, user):
        resp = self.client.post(
            reverse('token_obtain_pair'),
            {'username': user.username, 'password': 'pw'},
        )
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + resp.data['access'])

    def test_vendor_me_returns_json_200_with_no_orders(self):
        self._auth(self.vendor)
        resp = self.client.get('/api/orders/?vendor=me')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn('application/json', resp['Content-Type'])

    def test_customer_list_returns_json_200_with_no_orders(self):
        self._auth(self.customer)
        resp = self.client.get('/api/orders/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn('application/json', resp['Content-Type'])

    def test_vendor_me_returns_their_order(self):
        product = Product.objects.create(
            vendor=self.vendor, category=self.category,
            name_en='Phone', name_rw='Phone', price='1000.00', stock=5,
        )
        order = Order.objects.create(customer=self.customer, total_amount=2000)
        from orders.models import OrderItem
        OrderItem.objects.create(order=order, product=product, quantity=2, price=1000)

        self._auth(self.vendor)
        resp = self.client.get('/api/orders/?vendor=me')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        body = resp.json()
        rows = body['results'] if isinstance(body, dict) and 'results' in body else body
        self.assertTrue(any(r['id'] == order.id for r in rows))

    def test_customer_list_serializes_guest_order_alongside_own(self):
        """Guest orders (customer=NULL) coexist in the DB with authed orders.
        The customer list is scoped to customer=request.user, so the guest
        row won't be in it — but a buggy serializer that dereferences
        order.customer.* unconditionally would still 500 if any guest
        order ever participated in a related lookup. Build one to lock
        in the null-safe path."""
        Order.objects.create(
            guest_name='Walk-in', guest_email='', guest_phone='', total_amount=0
        )
        Order.objects.create(customer=self.customer, total_amount=500)

        self._auth(self.customer)
        resp = self.client.get('/api/orders/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        body = resp.json()
        rows = body['results'] if isinstance(body, dict) and 'results' in body else body
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['customer_name'], self.customer.username)

    def test_unparseable_vendor_param_returns_empty_not_500(self):
        self._auth(self.customer)
        resp = self.client.get('/api/orders/?vendor=not-a-number')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        body = resp.json()
        rows = body['results'] if isinstance(body, dict) and 'results' in body else body
        self.assertEqual(rows, [])
