"""Dashboard KPI detail panels: /api/admin/dashboard/kpi/<metric>/."""
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from analytics.models import AppDownloadRecord, SiteVisit
from orders.models import Order, OrderItem
from products.models import Category, Product
from users.models import VendorProfile, VendorSubscription

User = get_user_model()
METRICS = ['revenue', 'orders', 'system_orders', 'whatsapp_orders', 'whatsapp_clicks', 'visitors',
           'cloudflare', 'downloads', 'active_sellers', 'new_sellers', 'active_users']


@override_settings(CLOUDFLARE_API_TOKEN='', CLOUDFLARE_ZONE_ID='')
class KpiDetailTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_user(username='boss', password='x', role='ADMIN', is_superuser=True)
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        vendor = User.objects.create_user(username='v', email='v@x.rw', password='x', role='VENDOR')
        self.shop = VendorProfile.objects.create(
            user=vendor, shop_name='Kigali Kicks', payment_phone='0788', address='x', handle='kigalikicks',
            is_approved=True, subscription_expiry=date.today() + timedelta(days=3), whatsapp_clicks=4)
        cat = Category.objects.create(name_en='Shoes', name_rw='Inkweto', slug='shoes')
        p = Product.objects.create(vendor=vendor, category=cat, name_en='Sneaker', name_rw='S', price=20000, stock=5)
        for src, st in [('WEBSITE', 'DELIVERED'), ('WEBSITE', 'PENDING'), ('WHATSAPP', 'CANCELLED')]:
            o = Order.objects.create(total_amount=20000, order_source=src, status=st)
            OrderItem.objects.create(order=o, product=p, quantity=2, price=10000)
        VendorSubscription.objects.create(vendor=self.shop, package='PREMIUM', amount=10000, status='APPROVED',
                                          approved_at=timezone.now(), end_date=date.today() + timedelta(days=3))
        for vid in ('a' * 10, 'a' * 10, 'b' * 10):
            SiteVisit.objects.create(visitor_id=vid, host='icyuzi.rw', path='/')
        AppDownloadRecord.objects.create()
        today = date.today().isoformat()
        self.params = {'start_date': (date.today() - timedelta(days=6)).isoformat(), 'end_date': today}

    def get(self, metric):
        return self.client.get(f'/api/admin/dashboard/kpi/{metric}/', self.params)

    def test_every_metric_has_the_shape(self):
        for m in METRICS:
            r = self.get(m)
            self.assertEqual(r.status_code, 200, m)
            for key in ('metric', 'title', 'unit', 'total', 'stats', 'breakdowns', 'series', 'recent', 'note'):
                self.assertIn(key, r.data, f'{m}.{key}')
            if r.data['series']:
                self.assertEqual(len(r.data['series']['points']), 7, m)

    def test_orders_numbers(self):
        d = self.get('orders').data
        self.assertEqual(d['total'], 3)
        self.assertEqual(sum(p['orders'] for p in d['series']['points']), 3)
        stats = {s['label']: s['value'] for s in d['stats']}
        self.assertEqual(stats['Order value (excl. cancelled)'], 40000)
        self.assertEqual(stats['Delivered'], 1)
        self.assertEqual(self.get('whatsapp_orders').data['total'], 1)
        self.assertEqual(self.get('system_orders').data['total'], 2)
        top = [b for b in d['breakdowns'] if b['title'] == 'Top shops'][0]['rows']
        self.assertEqual(top[0], {'label': 'Kigali Kicks', 'value': 3})

    def test_visitors_and_revenue(self):
        v = self.get('visitors').data
        self.assertEqual(v['total'], 2)
        self.assertEqual({s['label']: s['value'] for s in v['stats']}['Returning visitors'], 1)
        rv = self.get('revenue').data
        self.assertEqual(rv['total'], 10000)
        self.assertEqual(rv['breakdowns'][0]['rows'][0]['label'], 'VIP')
        self.assertEqual(rv['recent']['rows'][0]['label'], 'Kigali Kicks')

    def test_sellers_and_clicks(self):
        s = self.get('active_sellers').data
        self.assertEqual({x['label']: x['value'] for x in s['stats']}['Paid & current'], 1)
        self.assertEqual(s['recent']['rows'][0]['label'], 'Kigali Kicks')     # ends within 7 days
        self.assertEqual(self.get('whatsapp_clicks').data['breakdowns'][0]['rows'][0]['value'], 4)

    def test_cloudflare_not_configured_is_not_an_error(self):
        d = self.get('cloudflare').data
        self.assertIsNone(d['total'])
        self.assertIn('not configured', d['note'])

    def test_unknown_metric_and_permissions(self):
        self.assertEqual(self.get('nope').status_code, 404)
        c = APIClient()
        c.force_authenticate(User.objects.create_user(username='c', password='x'))
        self.assertEqual(c.get('/api/admin/dashboard/kpi/orders/', self.params).status_code, 403)
