"""Cash on delivery on a shop's own website is opt-in per shop.

MoMo (`pay_now`) is always accepted there; `pay_on_delivery` only when the
vendor turned on VendorProfile.accepts_pay_on_delivery (off by default).
Marketplace checkout is unaffected.
"""
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from orders.models import Order
from products.models import Category, Product
from users.handles import shop_handle_from_origin
from users.models import VendorProfile

User = get_user_model()


class ShopWebsiteCheckoutTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.vendor = User.objects.create_user(username='v', password='x', role='VENDOR')
        self.cat = Category.objects.create(name_en='Shoes', name_rw='Inkweto', slug='shoes')
        self.shop = VendorProfile.objects.create(
            user=self.vendor, shop_name='Kigali Kicks', payment_phone='0788123456',
            address='KN 2 Ave', handle='kigalikicks', is_approved=True,
            subscription_expiry=date.today() + timedelta(days=30),
        )
        self.product = Product.objects.create(
            vendor=self.vendor, category=self.cat, name_en='Sneaker', name_rw='Sneaker',
            price=20000, stock=5,
        )

    def _order(self, payment_method, channel=None, origin=None):
        body = {
            'shipping_address': 'KG 1 St, Kigali',
            'payment_method': payment_method,
            'items_write': [{'product_id': self.product.id, 'quantity': 2}],
            'guest_customer': {'name': 'Aline', 'phone': '0788000000'},
        }
        if channel:
            body['checkout_channel'] = channel
        extra = {'HTTP_ORIGIN': origin} if origin else {}
        return self.client.post('/api/orders/', body, format='json', **extra)

    def test_default_is_off(self):
        self.assertFalse(self.shop.accepts_pay_on_delivery)

    def test_website_rejects_pay_on_delivery_when_off(self):
        res = self._order('pay_on_delivery', channel='shop_website')
        self.assertEqual(res.status_code, 400)
        self.assertIn('pay on delivery', str(res.data).lower())
        self.assertEqual(Order.objects.count(), 0)

    def test_origin_header_alone_marks_a_website_order(self):
        res = self._order('pay_on_delivery', origin='https://kigalikicks.icyuzi.rw')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(Order.objects.count(), 0)

    def test_website_accepts_momo_when_off(self):
        res = self._order('pay_now', channel='shop_website')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['payment_method'], 'pay_now')
        self.assertEqual(res.data['momo_pay']['payee_phone'], '0788123456')
        self.assertEqual(res.data['momo_pay']['amount'], 40000)

    def test_website_accepts_pay_on_delivery_when_on(self):
        self.shop.accepts_pay_on_delivery = True
        self.shop.save(update_fields=['accepts_pay_on_delivery'])
        res = self._order('pay_on_delivery', channel='shop_website')
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data['payment_method'], 'pay_on_delivery')

    def test_marketplace_checkout_unchanged(self):
        res = self._order('pay_on_delivery', origin='https://icyuzi.rw')
        self.assertEqual(res.status_code, 201, res.data)

    def test_vendor_can_toggle_it(self):
        self.client.force_authenticate(self.vendor)
        res = self.client.patch(f'/api/shops/{self.shop.pk}/',
                                {'accepts_pay_on_delivery': 'true'}, format='multipart')
        self.assertEqual(res.status_code, 200, res.data)
        self.shop.refresh_from_db()
        self.assertTrue(self.shop.accepts_pay_on_delivery)
        self.assertTrue(res.data['accepts_pay_on_delivery'])

    def test_storefront_payload_exposes_flag(self):
        res = self.client.get(f'/api/shops/{self.shop.pk}/storefront/')
        self.assertEqual(res.status_code, 200)
        self.assertIs(res.data['shop']['accepts_pay_on_delivery'], False)

    def test_origin_parser(self):
        self.assertEqual(shop_handle_from_origin('https://kigalikicks.icyuzi.rw'), 'kigalikicks')
        self.assertIsNone(shop_handle_from_origin('https://icyuzi.rw'))
        self.assertIsNone(shop_handle_from_origin('https://www.icyuzi.rw'))
        self.assertIsNone(shop_handle_from_origin('https://a.b.icyuzi.rw'))
        self.assertIsNone(shop_handle_from_origin('https://evil-icyuzi.rw'))
        self.assertIsNone(shop_handle_from_origin(''))
