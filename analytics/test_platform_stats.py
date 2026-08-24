"""Tests for the public platform-stats endpoint behind the About page.

The point of this endpoint is that it does NOT apply `_public_shop_q()`. The
About page was reading the browse-filtered shop and product lists, so it
advertised only the shops a shopper can currently see. These tests pin the
"count everything" behaviour, since a well-meaning change to reuse the public
queryset would silently shrink the numbers again.
"""

import datetime

from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework import status
from rest_framework.test import APITestCase

from products.models import Category, Product
from users.models import VendorProfile

User = get_user_model()

URL = '/api/analytics/platform-stats/'


def _vendor(email, *, approved, expiry_days=None, district=None):
    user = User.objects.create_user(username=email, email=email,
                                    password='pw-12345', role='VENDOR')
    profile, _ = VendorProfile.objects.get_or_create(
        user=user, defaults={'shop_name': email})
    profile.is_approved = approved
    if expiry_days is not None:
        profile.subscription_expiry = datetime.date.today() + datetime.timedelta(days=expiry_days)
    if district is not None:
        profile.district = district
    profile.save()
    return user, profile


class PlatformStatsTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.category = Category.objects.create(name_en='Phones', name_rw='Telefoni', slug='phones')

        # One of each state the About page used to miss.
        self.active_user, _ = _vendor('active@test.rw', approved=True, expiry_days=90)
        self.expired_user, _ = _vendor('expired@test.rw', approved=True, expiry_days=-30)
        self.pending_user, _ = _vendor('pending@test.rw', approved=False)

        for user in (self.active_user, self.expired_user, self.pending_user):
            Product.objects.create(vendor=user, category=self.category,
                                   name_en='Item', name_rw='Ikintu', price=1000, stock=1)

    def test_endpoint_is_public(self):
        res = self.client.get(URL)
        self.assertEqual(res.status_code, status.HTTP_200_OK)

    def test_expired_and_pending_vendors_are_counted(self):
        """The whole reason this endpoint exists."""
        res = self.client.get(URL)
        self.assertEqual(res.data['vendors'], 3)

    def test_products_from_hidden_shops_are_counted(self):
        res = self.client.get(URL)
        self.assertEqual(res.data['products'], 3)

    def test_inactive_products_are_counted(self):
        Product.objects.create(vendor=self.active_user, category=self.category,
                               name_en='Hidden', name_rw='Hidden', price=500,
                               stock=0, is_active=False)
        res = self.client.get(URL)
        self.assertEqual(res.data['products'], 4)

    def test_districts_counts_distinct_values_only(self):
        from locations.models import District, Province
        province = Province.objects.create(name_en='Kigali')
        kicukiro = District.objects.create(name_en='Kicukiro', province=province)
        gasabo = District.objects.create(name_en='Gasabo', province=province)

        _vendor('d1@test.rw', approved=True, expiry_days=30, district=kicukiro)
        _vendor('d2@test.rw', approved=False, district=kicukiro)   # same district
        _vendor('d3@test.rw', approved=True, expiry_days=-5, district=gasabo)

        cache.clear()
        res = self.client.get(URL)
        self.assertEqual(res.data['districts'], 2)

    def test_vendors_without_a_district_do_not_inflate_the_count(self):
        res = self.client.get(URL)
        self.assertEqual(res.data['districts'], 0)

    def test_a_second_request_is_served_from_cache(self):
        first = self.client.get(URL).data
        _vendor('later@test.rw', approved=True, expiry_days=30)
        self.assertEqual(self.client.get(URL).data, first)

        cache.clear()
        self.assertEqual(self.client.get(URL).data['vendors'], 4)

    def test_no_shop_rows_are_exposed(self):
        """Aggregates only — counting hidden shops must not reveal them."""
        res = self.client.get(URL)
        self.assertEqual(set(res.data.keys()), {'vendors', 'products', 'districts'})
