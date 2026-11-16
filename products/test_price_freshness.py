"""Keeping prices current: price_confirmed_at, the vendor price editor, the
no-login confirm link, the reminder email and last_seen_at."""
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from products.models import Category, Product
from products.price_freshness import price_status
from products.price_views import make_confirm_token
from users.models import VendorProfile

User = get_user_model()


class PriceFreshnessTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.cat = Category.objects.create(name_en='Shoes', name_rw='Inkweto', slug='shoes')
        self.vendor = User.objects.create_user(username='v', email='owner@kicks.rw', password='x', role='VENDOR')
        self.shop = VendorProfile.objects.create(
            user=self.vendor, shop_name='Kigali Kicks', payment_phone='0788', address='KN 2 Ave',
            handle='kigalikicks', is_approved=True, subscription_expiry=date.today() + timedelta(days=30))
        self.other = User.objects.create_user(username='o', email='o@x.rw', password='x', role='VENDOR')
        self.other_shop = VendorProfile.objects.create(
            user=self.other, shop_name='Other', payment_phone='0788', address='x', handle='othershop',
            is_approved=True, subscription_expiry=date.today() + timedelta(days=30))
        self.p1 = self._product(self.vendor, 'Sneaker', 20000)
        self.p2 = self._product(self.vendor, 'Boot', 40000)
        self.foreign = self._product(self.other, 'Theirs', 1000)

    def _product(self, vendor, name, price):
        return Product.objects.create(vendor=vendor, category=self.cat, name_en=name, name_rw=name, price=price, stock=5)

    def _age(self, product, days):
        Product.objects.filter(pk=product.pk).update(price_confirmed_at=timezone.now() - timedelta(days=days))
        product.refresh_from_db()

    # ── price_confirmed_at ──
    def test_new_product_is_confirmed_now(self):
        self.assertIsNotNone(self.p1.price_confirmed_at)
        self.assertEqual(price_status(self.p1.price_confirmed_at), 'fresh')

    def test_price_change_moves_it_other_edits_do_not(self):
        self._age(self.p1, 40)
        old = self.p1.price_confirmed_at
        self.p1.stock = 9
        self.p1.save()
        self.p1.refresh_from_db()
        self.assertEqual(self.p1.price_confirmed_at, old)          # stock only
        self.p1.price = Decimal('21000.00')
        self.p1.save()
        self.p1.refresh_from_db()
        self.assertGreater(self.p1.price_confirmed_at, old)        # real price change

    def test_same_price_in_another_form_is_not_a_change(self):
        self._age(self.p1, 40)
        old = self.p1.price_confirmed_at
        self.p1.price = 20000          # int, loaded as Decimal('20000.00')
        self.p1.save()
        self.p1.refresh_from_db()
        self.assertEqual(self.p1.price_confirmed_at, old)

    def test_status_thresholds(self):
        now = timezone.now()
        self.assertEqual(price_status(now - timedelta(days=29), now), 'fresh')
        self.assertEqual(price_status(now - timedelta(days=30), now), 'aging')
        self.assertEqual(price_status(now - timedelta(days=60), now), 'stale')
        self.assertIsNone(price_status(None, now))

    def test_product_api_exposes_status(self):
        self._age(self.p1, 65)
        res = self.client.get(f'/api/products/{self.p1.pk}/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['price_status'], 'stale')
        self.assertEqual(res.data['price_age_days'], 65)

    # ── vendor price editor ──
    def test_editor_lists_only_own_products_oldest_first(self):
        self._age(self.p2, 50)
        self.client.force_authenticate(self.vendor)
        res = self.client.get('/api/vendor/prices/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual([p['id'] for p in res.data['products']], [self.p2.pk, self.p1.pk])
        self.assertEqual(res.data['summary']['needs_review'], 1)
        self.assertEqual(res.data['products'][0]['price_status'], 'aging')

    def test_bulk_save_updates_own_and_ignores_foreign(self):
        self._age(self.p1, 50)
        self.client.force_authenticate(self.vendor)
        res = self.client.patch('/api/vendor/prices/', {'items': [
            {'id': self.p1.pk, 'price': '22000', 'original_price': '25000'},
            {'id': self.foreign.pk, 'price': '1'},
        ]}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['updated'], 1)
        self.p1.refresh_from_db(); self.foreign.refresh_from_db()
        self.assertEqual(self.p1.price, Decimal('22000.00'))
        self.assertEqual(self.p1.original_price, Decimal('25000.00'))
        self.assertEqual(price_status(self.p1.price_confirmed_at), 'fresh')
        self.assertEqual(self.foreign.price, Decimal('1000.00'))

    def test_bulk_save_rejects_bad_prices(self):
        self.client.force_authenticate(self.vendor)
        for bad in ('0', '-5', 'abc', ''):
            res = self.client.patch('/api/vendor/prices/', {'items': [{'id': self.p1.pk, 'price': bad}]}, format='json')
            self.assertEqual(res.status_code, 400, bad)

    def test_confirm_all(self):
        self._age(self.p1, 50); self._age(self.p2, 70); self._age(self.foreign, 70)
        self.client.force_authenticate(self.vendor)
        res = self.client.post('/api/vendor/prices/confirm/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['confirmed'], 2)
        self.assertEqual(res.data['summary']['needs_review'], 0)
        self.foreign.refresh_from_db()
        self.assertEqual(price_status(self.foreign.price_confirmed_at), 'stale')

    def test_editor_needs_a_shop(self):
        customer = User.objects.create_user(username='c', password='x', role='CUSTOMER')
        self.client.force_authenticate(customer)
        self.assertEqual(self.client.get('/api/vendor/prices/').status_code, 403)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get('/api/vendor/prices/').status_code, (401, 403))

    # ── no-login confirm link ──
    def test_confirm_link_confirms_without_login(self):
        self._age(self.p1, 50); self._age(self.foreign, 50)
        token = make_confirm_token(self.shop)
        res = self.client.get('/api/vendor/prices/confirm-link/', {'token': token})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['shop_name'], 'Kigali Kicks')
        self.assertEqual(res.data['summary']['needs_review'], 1)
        res = self.client.post('/api/vendor/prices/confirm-link/', {'token': token}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['confirmed'], 2)
        self.p1.refresh_from_db(); self.foreign.refresh_from_db()
        self.assertEqual(price_status(self.p1.price_confirmed_at), 'fresh')
        self.assertEqual(price_status(self.foreign.price_confirmed_at), 'aging')   # other shop untouched

    def test_confirm_link_rejects_forged_and_expired(self):
        res = self.client.post('/api/vendor/prices/confirm-link/', {'token': 'nonsense'}, format='json')
        self.assertEqual(res.status_code, 400)
        token = make_confirm_token(self.shop)
        with override_settings(PRICE_CONFIRM_LINK_DAYS=0):
            import time; time.sleep(1.1)
            res = self.client.post('/api/vendor/prices/confirm-link/', {'token': token}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data['code'], 'invalid_link')

    # ── reminder email ──
    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                       DEFAULT_FROM_EMAIL='Icyuzi <info@icyuzi.rw>', FRONTEND_URL='https://www.icyuzi.rw')
    def test_reminder_goes_once_to_shops_with_stale_prices(self):
        self._age(self.p1, 45)            # Kigali Kicks: one stale product
        out = StringIO()
        call_command('send_price_reminders', stdout=out)
        self.assertEqual(len(mail.outbox), 1)                     # Other shop is fresh → nothing
        msg = mail.outbox[0]
        self.assertEqual(msg.to, ['owner@kicks.rw'])
        self.assertIn('Kigali Kicks', msg.subject)
        html = msg.alternatives[0][0]
        self.assertIn('Sneaker', html)
        self.assertNotIn('Boot', html)                            # fresh product not listed
        self.assertIn('https://www.icyuzi.rw/prices/confirm?token=', html)
        self.assertIn('https://www.icyuzi.rw/dashboard/vendor/prices', html)
        # The link in the email really works.
        token = html.split('/prices/confirm?token=')[1].split('"')[0]
        res = self.client.post('/api/vendor/prices/confirm-link/', {'token': token}, format='json')
        self.assertEqual(res.status_code, 200)
        # Not again within PRICE_REMINDER_EVERY_DAYS, even if still stale.
        self._age(self.p1, 45)
        call_command('send_price_reminders', stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_dry_run_sends_nothing(self):
        self._age(self.p1, 45)
        out = StringIO()
        call_command('send_price_reminders', '--dry-run', stdout=out)
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn('would remind', out.getvalue())
        self.shop.refresh_from_db()
        self.assertIsNone(self.shop.price_reminder_sent_at)

    # ── last_seen_at ──
    def test_signed_in_request_records_last_seen(self):
        self.assertIsNone(self.vendor.last_seen_at)
        token = str(AccessToken.for_user(self.vendor))
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        self.client.get('/api/vendor/prices/')
        self.vendor.refresh_from_db()
        first = self.vendor.last_seen_at
        self.assertIsNotNone(first)
        self.client.get('/api/vendor/prices/')          # within 15 min → not rewritten
        self.vendor.refresh_from_db()
        self.assertEqual(self.vendor.last_seen_at, first)


class _InlineThread:
    """Runs the admin send 'in the background' immediately, so tests can check the outbox."""
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target, self._args, self._kwargs = target, args, kwargs or {}

    def start(self):
        self._target(*self._args, **self._kwargs)


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   DEFAULT_FROM_EMAIL='Icyuzi <info@icyuzi.rw>')
class AdminPriceReminderTests(TestCase):
    """The Broadcast page's "Price reminders" panel: preview, then send now."""

    def setUp(self):
        self.client = APIClient()
        self.cat = Category.objects.create(name_en='Shoes', name_rw='Inkweto', slug='shoes')
        self.admin = User.objects.create_user(username='admin', password='x', role='ADMIN')
        self.shops = []
        for i in range(2):
            vendor = User.objects.create_user(username=f'v{i}', email=f'v{i}@x.rw', password='x', role='VENDOR')
            shop = VendorProfile.objects.create(
                user=vendor, shop_name=f'Shop {i}', payment_phone='0788', address='x', handle=f'shopno{i}',
                is_approved=True, subscription_expiry=date.today() + timedelta(days=30))
            p = Product.objects.create(vendor=vendor, category=self.cat, name_en=f'P{i}', name_rw=f'P{i}', price=100, stock=1)
            Product.objects.filter(pk=p.pk).update(price_confirmed_at=timezone.now() - timedelta(days=40))
            self.shops.append(shop)

    def _send(self, body=None):
        with mock.patch('products.price_admin_views.threading.Thread', _InlineThread):
            return self.client.post('/api/admin/price-reminders/send/', body or {}, format='json')

    def test_admin_only(self):
        vendor = self.shops[0].user
        self.client.force_authenticate(vendor)
        self.assertEqual(self.client.get('/api/admin/price-reminders/').status_code, 403)
        self.assertEqual(self.client.post('/api/admin/price-reminders/send/', {}, format='json').status_code, 403)
        self.assertEqual(len(mail.outbox), 0)

    def test_preview_lists_due_shops(self):
        self.client.force_authenticate(self.admin)
        res = self.client.get('/api/admin/price-reminders/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual({r['shop_name'] for r in res.data['due']}, {'Shop 0', 'Shop 1'})
        row = res.data['due'][0]
        self.assertEqual(row['stale_count'], 1)
        self.assertEqual(row['oldest_days'], 40)
        self.assertEqual(res.data['waiting'], [])
        self.assertEqual(len(mail.outbox), 0)                         # preview never sends

    def test_send_now_then_nothing_twice(self):
        self.client.force_authenticate(self.admin)
        res = self._send()
        self.assertEqual(res.status_code, 202)
        self.assertEqual(res.data['queued'], 2)
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['v0@x.rw', 'v1@x.rw'])
        # A second click (or the scheduled job) finds nobody due.
        res = self._send()
        self.assertEqual(res.data['queued'], 0)
        self.assertEqual(len(mail.outbox), 2)
        # …and the preview now shows both as waiting out the gap.
        preview = self.client.get('/api/admin/price-reminders/').data
        self.assertEqual(preview['due'], [])
        self.assertEqual(len(preview['waiting']), 2)
        self.assertIsNotNone(preview['waiting'][0]['next_reminder_at'])

    def test_send_to_chosen_shops_only(self):
        self.client.force_authenticate(self.admin)
        res = self._send({'shop_ids': [self.shops[1].pk]})
        self.assertEqual(res.data['queued'], 1)
        self.assertEqual([m.to[0] for m in mail.outbox], ['v1@x.rw'])

    def test_bad_shop_ids(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self._send({'shop_ids': 'all'}).status_code, 400)
        self.assertEqual(self._send({'shop_ids': []}).status_code, 400)

    def test_claim_blocks_a_double_send(self):
        from products.price_reminders import claim
        now = timezone.now()
        self.assertTrue(claim(self.shops[0], now))
        self.assertFalse(claim(self.shops[0], now))                   # second sender loses

    def test_failed_send_gives_the_slot_back(self):
        from products.price_reminders import send_reminder
        with mock.patch('products.price_reminders.EmailMultiAlternatives.send', side_effect=OSError('down')):
            self.assertEqual(send_reminder(self.shops[0]), 'failed')
        self.shops[0].refresh_from_db()
        self.assertIsNone(self.shops[0].price_reminder_sent_at)      # still due next time
