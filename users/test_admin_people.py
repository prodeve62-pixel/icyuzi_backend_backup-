"""Admin user-detail and order-customer panels."""
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from orders.models import Order, OrderItem
from products.models import Category, Product
from users.models import VendorProfile

User = get_user_model()


class AdminPeopleTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_user(username='admin', password='x', role='ADMIN')
        self.vendor = User.objects.create_user(username='v', email='v@kicks.rw', password='x', role='VENDOR',
                                               phone_number='0788000001')
        self.shop = VendorProfile.objects.create(
            user=self.vendor, shop_name='Kigali Kicks', payment_phone='0788', address='KN 2 Ave',
            handle='kigalikicks', is_approved=True, subscription_expiry=date.today() + timedelta(days=30),
            whatsapp_number='0788000002')
        cat = Category.objects.create(name_en='Shoes', name_rw='Inkweto', slug='shoes')
        self.product = Product.objects.create(vendor=self.vendor, category=cat, name_en='Sneaker',
                                              name_rw='Sneaker', price=20000, stock=5)
        self.customer = User.objects.create_user(username='aline', email='aline@x.rw', password='x',
                                                 first_name='Aline', last_name='U', phone_number='0788111222')

    def _order(self, customer=None, status='PENDING', total=20000, **guest):
        order = Order.objects.create(customer=customer, status=status, total_amount=total, **guest)
        OrderItem.objects.create(order=order, product=self.product, quantity=2, price=10000)
        return order

    def test_staff_only(self):
        url = f'/api/users/admin/users/{self.customer.id}/'
        self.assertIn(self.client.get(url).status_code, (401, 403))
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.get(url).status_code, 403)
        o = self._order(self.customer)
        self.assertEqual(self.client.get(f'/api/admin/orders/{o.id}/customer/').status_code, 403)

    def test_user_detail_with_orders(self):
        self._order(self.customer)
        self._order(self.customer, total=5000)
        self._order(self.customer, status='CANCELLED', total=99999)
        self.client.force_authenticate(self.admin)
        r = self.client.get(f'/api/users/admin/users/{self.customer.id}/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['full_name'], 'Aline U')
        self.assertEqual(r.data['phone_number'], '0788111222')
        self.assertIsNone(r.data['shop'])
        self.assertEqual(r.data['orders']['count'], 3)
        self.assertEqual(r.data['orders']['total_spent'], 25000)   # cancelled not counted
        self.assertEqual(r.data['orders']['recent'][0]['shop_name'], 'Kigali Kicks')
        self.assertEqual(r.data['orders']['recent'][0]['item_count'], 2)
        # Same view on the /api/admin/ alias.
        self.assertEqual(self.client.get(f'/api/admin/users/{self.customer.id}/').status_code, 200)

    def test_vendor_detail_has_shop(self):
        self.client.force_authenticate(self.admin)
        r = self.client.get(f'/api/users/admin/users/{self.vendor.id}/')
        self.assertEqual(r.data['shop']['shop_name'], 'Kigali Kicks')
        self.assertEqual(r.data['shop']['product_count'], 1)
        self.assertEqual(r.data['shop']['whatsapp_number'], '0788000002')
        self.assertTrue(r.data['shop']['shop_url'])

    def test_unknown_user_404(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get('/api/users/admin/users/999999/').status_code, 404)

    def test_order_customer_registered(self):
        o = self._order(self.customer)
        self.client.force_authenticate(self.admin)
        r = self.client.get(f'/api/admin/orders/{o.id}/customer/')
        self.assertEqual(r.data['type'], 'registered')
        self.assertEqual(r.data['user']['id'], self.customer.id)

    def test_order_customer_guest_groups_by_email_or_phone(self):
        o = self._order(guest_name='Guest Gina', guest_email='Gina@x.rw', guest_phone='0788999000')
        self._order(guest_email='gina@x.rw')                        # same email, other case
        self._order(guest_phone='0788999000')                       # same phone
        self._order(guest_email='someone@else.rw', guest_phone='0700')  # a stranger
        self._order(self.customer)                                  # registered, never mixed in
        self.client.force_authenticate(self.admin)
        r = self.client.get(f'/api/admin/orders/{o.id}/customer/')
        self.assertEqual(r.data['type'], 'guest')
        self.assertEqual(r.data['guest']['name'], 'Guest Gina')
        self.assertEqual(r.data['guest']['phone'], '0788999000')
        self.assertEqual(r.data['guest']['orders']['count'], 3)

    def test_guest_without_contact_is_just_that_order(self):
        o = self._order()
        self._order()
        self.client.force_authenticate(self.admin)
        r = self.client.get(f'/api/admin/orders/{o.id}/customer/')
        self.assertEqual(r.data['guest']['orders']['count'], 1)
