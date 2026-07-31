"""
Tests for /api/admin/dashboard/timeseries/ bucketing.

The admin dashboard lets an admin pick any window (the UI presets go up to
12 months and a custom range has no ceiling), so the timeseries endpoint has
to bucket by week/month instead of returning one point per day forever.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from orders.models import Order, OrderItem
from products.models import Category, Product

User = get_user_model()


class TimeseriesGroupingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_user(
            username='dash-admin', password='pw', role='ADMIN', is_superuser=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

        vendor = User.objects.create_user(username='dash-vendor', password='pw', role='VENDOR')
        category = Category.objects.create(name_en='Cat', name_rw='Cat', slug='cat')
        self.product = Product.objects.create(
            vendor=vendor, category=category, name_en='Thing', name_rw='Thing', price=1000,
        )

    def _order_on(self, when, source='WEBSITE'):
        """created_at is auto_now_add — write the timestamp back after insert."""
        order = Order.objects.create(customer=self.admin, order_source=source, total_amount=1000)
        Order.objects.filter(pk=order.pk).update(created_at=when)
        OrderItem.objects.create(order=order, product=self.product, quantity=1, price=1000)
        return order

    def _get(self, start, end, group_by=None):
        params = {'start_date': start.strftime('%Y-%m-%d'), 'end_date': end.strftime('%Y-%m-%d')}
        if group_by:
            params['group_by'] = group_by
        res = self.client.get('/api/admin/dashboard/timeseries/', params)
        self.assertEqual(res.status_code, 200, res.data)
        return res.data

    def test_short_window_stays_daily(self):
        end = timezone.now()
        start = end - timedelta(days=6)
        self._order_on(end - timedelta(days=2))

        rows = self._get(start, end, 'day')
        self.assertEqual(len(rows), 7)
        self.assertEqual(sum(r['system_orders'] for r in rows), 1)

    def test_year_window_is_coarsened_to_weeks(self):
        """A daily request over 12 months must not return 365 points."""
        end = timezone.now()
        start = end - timedelta(days=364)
        self._order_on(end - timedelta(days=200))

        rows = self._get(start, end, 'day')
        self.assertLessEqual(len(rows), 60)
        self.assertGreater(len(rows), 40)
        # Coarsening must not lose the order.
        self.assertEqual(sum(r['system_orders'] for r in rows), 1)

    def test_multi_year_window_is_monthly(self):
        end = timezone.now()
        start = end - timedelta(days=365 * 3)
        self._order_on(end - timedelta(days=400), source='WHATSAPP')

        rows = self._get(start, end)
        self.assertLessEqual(len(rows), 40)
        self.assertEqual(sum(r['whatsapp_orders'] for r in rows), 1)
        # Month labels carry the year so distant buckets stay distinguishable.
        self.assertRegex(rows[0]['date'], r'^[A-Z][a-z]{2} \d{4}$')

    def test_custom_range_in_the_past_is_accepted(self):
        """The UI's custom picker can select a window that ended long ago."""
        end = timezone.now() - timedelta(days=300)
        start = end - timedelta(days=10)
        self._order_on(end - timedelta(days=3))

        rows = self._get(start, end, 'day')
        self.assertEqual(len(rows), 11)
        self.assertEqual(sum(r['system_orders'] for r in rows), 1)

    def test_end_before_start_is_rejected(self):
        end = timezone.now()
        res = self.client.get('/api/admin/dashboard/timeseries/', {
            'start_date': end.strftime('%Y-%m-%d'),
            'end_date': (end - timedelta(days=5)).strftime('%Y-%m-%d'),
        })
        self.assertEqual(res.status_code, 400)
