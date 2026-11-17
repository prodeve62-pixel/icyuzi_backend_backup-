"""Admin Seller Activity: who keeps prices current, who stopped visiting, reminders."""
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from orders.models import Order, OrderItem
from products.models import Category, Product
from users.models import VendorProfile

User = get_user_model()
URL = '/api/admin/seller-activity/'


class _InlineThread:
    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@mock.patch('products.seller_activity.threading.Thread', _InlineThread)
@mock.patch('products.seller_activity.close_old_connections', lambda: None)
class SellerActivityTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.admin = User.objects.create_user(username='boss', password='x', role='ADMIN')
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.cat = Category.objects.create(name_en='Shoes', name_rw='I', slug='shoes')
        # busy: seen today, fresh prices
        self.busy = self._shop('busy', seen_days=0)
        self._product(self.busy, age_days=2)
        # away: seen 45 days ago, one stale price, a new order since
        self.away = self._shop('away', seen_days=45)
        p = self._product(self.away, age_days=50)
        o = Order.objects.create(total_amount=100)
        OrderItem.objects.create(order=o, product=p, quantity=1, price=100)
        # ghost: never signed in, no products
        self.ghost = self._shop('ghost', seen_days=None)

    def _shop(self, name, seen_days):
        u = User.objects.create_user(username=name, email=f'{name}@x.rw', password='x', role='VENDOR')
        if seen_days is not None:
            User.objects.filter(pk=u.pk).update(last_seen_at=self.now - timedelta(days=seen_days))
        return VendorProfile.objects.create(user=u, shop_name=name.title(), handle=f'{name}shop', payment_phone='0788',
                                            address='x', is_approved=True,
                                            subscription_expiry=date.today() + timedelta(days=30))

    def _product(self, shop, age_days):
        p = Product.objects.create(vendor=shop.user, category=self.cat, name_en='P', name_rw='P', price=100, stock=1)
        Product.objects.filter(pk=p.pk).update(price_confirmed_at=self.now - timedelta(days=age_days))
        return p

    def names(self, **params):
        r = self.client.get(URL, params)
        self.assertEqual(r.status_code, 200)
        return [row['shop_name'] for row in r.data['results']], r.data

    def test_summary_and_rows(self):
        names, data = self.names()
        self.assertEqual(names, ['Ghost', 'Away', 'Busy'])     # least recently seen first
        s = data['summary']
        self.assertEqual((s['total'], s['active'], s['inactive'], s['never'], s['stale'], s['up_to_date'], s['no_products']),
                         (3, 1, 2, 1, 1, 1, 1))
        self.assertEqual(s['prices_updated_this_week'], 1)
        away = [r for r in data['results'] if r['shop_name'] == 'Away'][0]
        self.assertEqual((away['days_since_seen'], away['stale_prices'], away['products']), (45, 1, 1))
        self.assertTrue(away['subscription_active'])

    def test_filters_search_and_ordering(self):
        self.assertEqual(self.names(status='inactive')[0], ['Ghost', 'Away'])
        self.assertEqual(self.names(status='never')[0], ['Ghost'])
        self.assertEqual(self.names(status='stale')[0], ['Away'])
        self.assertEqual(self.names(status='up_to_date')[0], ['Busy'])
        self.assertEqual(self.names(status='active')[0], ['Busy'])
        self.assertEqual(self.names(search='away@')[0], ['Away'])
        self.assertEqual(self.names(ordering='-last_seen')[0][0], 'Busy')

    def test_admin_only(self):
        c = APIClient()
        c.force_authenticate(self.busy.user)
        self.assertEqual(c.get(URL).status_code, 403)

    def test_inactive_reminder_once_a_week(self):
        ids = [self.busy.pk, self.away.pk, self.ghost.pk]
        r = self.client.post(URL + 'remind/', {'kind': 'inactive', 'shop_ids': ids}, format='json')
        self.assertEqual((r.status_code, r.data['queued']), (202, 3))
        self.assertEqual(len(mail.outbox), 3)
        away_mail = [m for m in mail.outbox if m.to == ['away@x.rw']][0]
        self.assertIn('45 days', away_mail.body)
        self.assertIn('1 new order since your last visit', away_mail.body)
        self.assertIn('1 price not confirmed', away_mail.body)
        r = self.client.post(URL + 'remind/', {'kind': 'inactive', 'shop_ids': ids}, format='json')
        self.assertEqual((r.data['queued'], r.data['skipped']), (0, 3))
        self.assertEqual(len(mail.outbox), 3)

    def test_price_reminder_only_for_stale_shops(self):
        r = self.client.post(URL + 'remind/', {'kind': 'prices', 'shop_ids': [self.busy.pk, self.away.pk]}, format='json')
        self.assertEqual((r.data['queued'], r.data['skipped']), (1, 1))
        self.assertEqual([m.to for m in mail.outbox], [['away@x.rw']])
        self.away.refresh_from_db()
        self.assertIsNotNone(self.away.price_reminder_sent_at)

    def test_failed_send_releases_the_claim(self):
        with mock.patch('products.seller_activity.EmailMultiAlternatives.send', side_effect=OSError):
            self.client.post(URL + 'remind/', {'kind': 'inactive', 'shop_ids': [self.away.pk]}, format='json')
        self.away.refresh_from_db()
        self.assertIsNone(self.away.activity_reminder_sent_at)

    def test_bad_requests(self):
        for body in ({'kind': 'spam', 'shop_ids': [1]}, {'kind': 'prices', 'shop_ids': []},
                     {'kind': 'prices', 'shop_ids': 'all'}, {'kind': 'prices', 'shop_ids': ['x']}):
            self.assertEqual(self.client.post(URL + 'remind/', body, format='json').status_code, 400, body)
