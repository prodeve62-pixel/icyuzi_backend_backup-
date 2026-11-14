"""Cash on delivery on a shop's own website is opt-in per shop.

MoMo (`pay_now`) is always accepted there; `pay_on_delivery` only when the
vendor turned on VendorProfile.accepts_pay_on_delivery (off by default).
Marketplace checkout is unaffected.
"""
from datetime import date, timedelta

from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from orders.models import Order
from products.models import Category, Product
from users.handles import shop_handle_from_origin
from users.models import VendorProfile

User = get_user_model()


@mock.patch('orders.views._send_email_async', lambda *args: None)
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

    def _order(self, payment_method, channel=None, origin=None, email='aline@example.com'):
        body = {
            'shipping_address': 'KG 1 St, Kigali',
            'payment_method': payment_method,
            'items_write': [{'product_id': self.product.id, 'quantity': 2}],
            'guest_customer': {'name': 'Aline', 'phone': '0788000000', 'email': email},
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

    def test_website_guest_needs_an_email(self):
        res = self._order('pay_now', channel='shop_website', email='')
        self.assertEqual(res.status_code, 400)
        self.assertIn('email', str(res.data).lower())
        self.assertEqual(Order.objects.count(), 0)

    def test_marketplace_guest_email_still_optional(self):
        res = self._order('pay_on_delivery', email='')
        self.assertEqual(res.status_code, 201, res.data)

    def test_origin_parser(self):
        self.assertEqual(shop_handle_from_origin('https://kigalikicks.icyuzi.rw'), 'kigalikicks')
        self.assertIsNone(shop_handle_from_origin('https://icyuzi.rw'))
        self.assertIsNone(shop_handle_from_origin('https://www.icyuzi.rw'))
        self.assertIsNone(shop_handle_from_origin('https://a.b.icyuzi.rw'))
        self.assertIsNone(shop_handle_from_origin('https://evil-icyuzi.rw'))
        self.assertIsNone(shop_handle_from_origin(''))


def _run_now(fn, *args):
    fn(*args)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   DEFAULT_FROM_EMAIL='Icyuzi <info@icyuzi.rw>')
@mock.patch('orders.views._send_email_async', _run_now)
class NewOrderEmailTests(TestCase):
    """Every checkout emails the customer and the vendor, once each."""

    def setUp(self):
        self.client = APIClient()
        self.vendor = User.objects.create_user(username='v', email='owner@kicks.rw',
                                               password='x', role='VENDOR')
        cat = Category.objects.create(name_en='Shoes', name_rw='Inkweto', slug='shoes')
        self.shop = VendorProfile.objects.create(
            user=self.vendor, shop_name='Kigali Kicks', payment_phone='0788123456',
            payment_name='Aline Uwase', address='KN 2 Ave', handle='kigalikicks',
            is_approved=True, subscription_expiry=date.today() + timedelta(days=30),
            email_public='hello@kicks.rw',
        )
        self.product = Product.objects.create(
            vendor=self.vendor, category=cat, name_en='Sneaker', name_rw='Sneaker',
            price=20000, stock=5,
        )

    def _post(self, payment_method='pay_now', channel='shop_website', email='buyer@example.com'):
        body = {
            'shipping_address': 'KG 1 St, Kigali',
            'payment_method': payment_method,
            'items_write': [{'product_id': self.product.id, 'quantity': 2}],
            'guest_customer': {'name': 'Aline', 'phone': '0788000000', 'email': email},
        }
        if channel:
            body['checkout_channel'] = channel
        return self.client.post('/api/orders/', body, format='json')

    def _by_recipient(self):
        return {m.to[0]: m for m in mail.outbox}

    def test_website_order_emails_customer_and_vendor_once_each(self):
        res = self._post()
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(len(mail.outbox), 2)
        sent = self._by_recipient()
        self.assertEqual(set(sent), {'buyer@example.com', 'owner@kicks.rw'})

        customer = sent['buyer@example.com']
        self.assertIn('Kigali Kicks', customer.subject)
        self.assertIn(f"#{res.data['id']}", customer.subject)
        html = customer.alternatives[0][0]
        self.assertIn('0788123456', html)                 # MoMo number
        self.assertIn('40,000 RWF', html)                 # amount
        self.assertIn('*182*1*1*0788123456*40000#', html)  # dial code
        self.assertIn('https://kigalikicks.icyuzi.rw', html)
        self.assertEqual(customer.reply_to, ['hello@kicks.rw'])

        vendor = sent['owner@kicks.rw']
        self.assertIn(f"#{res.data['id']}", vendor.subject)
        self.assertIn(f"/dashboard/vendor/orders/{res.data['id']}", vendor.body)
        self.assertIn('0788000000', vendor.body)          # customer phone
        self.assertIn('your website', vendor.body)
        self.assertEqual(vendor.reply_to, ['buyer@example.com'])

    def test_pay_on_delivery_email_says_so(self):
        self.shop.accepts_pay_on_delivery = True
        self.shop.save(update_fields=['accepts_pay_on_delivery'])
        res = self._post(payment_method='pay_on_delivery')
        self.assertEqual(res.status_code, 201, res.data)
        customer = self._by_recipient()['buyer@example.com']
        self.assertIn('Pay on delivery', customer.body)
        self.assertNotIn('*182*', customer.body)

    def test_marketplace_order_emails_both_too(self):
        res = self._post(payment_method='pay_on_delivery', channel=None)
        self.assertEqual(res.status_code, 201, res.data)
        sent = self._by_recipient()
        self.assertEqual(set(sent), {'buyer@example.com', 'owner@kicks.rw'})
        self.assertIn('[Icyuzi]', sent['buyer@example.com'].subject)
        self.assertIn('Icyuzi Market', sent['owner@kicks.rw'].body)

    def test_customer_name_is_escaped_in_html(self):
        body = {
            'shipping_address': '<b>x</b>', 'payment_method': 'pay_now',
            'checkout_channel': 'shop_website',
            'items_write': [{'product_id': self.product.id, 'quantity': 1}],
            'guest_customer': {'name': '<script>x</script>', 'email': 'buyer@example.com'},
        }
        self.assertEqual(self.client.post('/api/orders/', body, format='json').status_code, 201)
        for m in mail.outbox:
            self.assertNotIn('<script>', m.alternatives[0][0])
