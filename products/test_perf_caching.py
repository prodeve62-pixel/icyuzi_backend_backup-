"""Tests for the customer-page performance work and the payout-field cleanup.

Covers the three things that made the shop page and the category list slow —
the per-card detail serializer, the uncached storefront payload, the uncached
category list — and the change that stopped public catalogue endpoints
publishing vendors' mobile-money details.
"""

import datetime

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from products.models import Category, Product, ProductImage
from products import storefront as sf
from products.storefront_cache import storefront_cache_key
from users.models import VendorProfile

User = get_user_model()


def _make_shop(handle='testshop', shop_name='Test Shop', email='v@test.rw'):
    user = User.objects.create_user(username=email, email=email,
                                    password='pw-12345', role='VENDOR')
    profile, _ = VendorProfile.objects.get_or_create(user=user, defaults={'shop_name': shop_name})
    profile.shop_name = shop_name
    profile.handle = handle
    profile.is_approved = True
    profile.subscription_expiry = datetime.date.today() + datetime.timedelta(days=365)
    profile.payment_phone = '0788000000'
    profile.payment_name = 'Test Payout Name'
    profile.save()
    return user, profile


def _make_products(user, category, count=6):
    made = []
    for i in range(count):
        product = Product.objects.create(
            vendor=user, category=category, name_en=f'Item {i}', name_rw=f'Ikintu {i}',
            price=1000 + i, stock=5,
        )
        # The rails exclude imageless products.
        ProductImage.objects.create(product=product, image='products/x.jpg', is_main=True)
        made.append(product)
    return made


class StorefrontCacheTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.category = Category.objects.create(name_en='Phones', name_rw='Telefoni', slug='phones')
        self.user, self.shop = _make_shop()
        _make_products(self.user, self.category)
        self.url = reverse('storefront-by-handle', args=['testshop']) \
            if self._has_named_route() else f'/api/shops/handle/{self.shop.handle}/storefront/'

    @staticmethod
    def _has_named_route():
        try:
            reverse('storefront-by-handle', args=['x'])
            return True
        except Exception:
            return False

    def test_second_request_is_served_from_cache(self):
        with CaptureQueriesContext(connection) as cold:
            first = self.client.get(self.url)
        with CaptureQueriesContext(connection) as warm:
            second = self.client.get(self.url)

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertLess(len(warm.captured_queries), len(cold.captured_queries))
        self.assertEqual(first.data['sections'], second.data['sections'])
        self.assertEqual(
            [p['id'] for p in first.data['featured_products']],
            [p['id'] for p in second.data['featured_products']],
        )

    def test_editing_a_product_drops_the_cached_page(self):
        self.client.get(self.url)
        self.assertIsNotNone(cache.get(storefront_cache_key(self.shop.pk)))

        product = Product.objects.filter(vendor=self.user).first()
        product.price = product.price + 500
        product.save()

        self.assertIsNone(cache.get(storefront_cache_key(self.shop.pk)))

    def test_editing_the_shop_drops_the_cached_page(self):
        self.client.get(self.url)
        self.shop.shop_name = 'Renamed'
        self.shop.save()
        self.assertIsNone(cache.get(storefront_cache_key(self.shop.pk)))

    def test_follow_state_is_never_served_from_another_visitor(self):
        """The one per-viewer value in the payload must not be cached."""
        follower = User.objects.create_user(username='f@test.rw', email='f@test.rw',
                                            password='pw-12345', role='CUSTOMER')
        from users.models import VendorFollower
        VendorFollower.objects.create(vendor=self.shop, user=follower)

        self.client.force_authenticate(follower)
        self.assertTrue(self.client.get(self.url).data['is_following'])

        self.client.force_authenticate(None)
        self.assertFalse(self.client.get(self.url).data['is_following'])

    def test_rails_do_not_use_the_detail_serializer(self):
        """A regression guard on the 251-query build."""
        cache.clear()
        with CaptureQueriesContext(connection) as ctx:
            self.client.get(self.url)
        self.assertLess(len(ctx.captured_queries), 90)


class StorefrontPrivacyTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.category = Category.objects.create(name_en='Phones', name_rw='Telefoni', slug='phones')
        self.user, self.shop = _make_shop(handle='privacyshop')
        _make_products(self.user, self.category, count=2)

    def test_public_page_does_not_publish_payout_details(self):
        res = self.client.get(f'/api/shops/handle/{self.shop.handle}/storefront/')
        shop = res.data['shop']
        for field in ('payment_phone', 'payment_name', 'tin_number', 'tin_file'):
            self.assertNotIn(field, shop, f'{field} must not be on the public storefront')


class CategoryCacheTests(APITestCase):
    def setUp(self):
        cache.clear()
        for name in ('Phones', 'Fashion', 'Food'):
            Category.objects.create(name_en=name, name_rw=name, slug=name.lower())

    def test_list_is_cached_between_requests(self):
        with CaptureQueriesContext(connection) as cold:
            first = self.client.get('/api/categories/')
        with CaptureQueriesContext(connection) as warm:
            second = self.client.get('/api/categories/')

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        # The project caches in the database, so a warm read is one indexed
        # row fetch rather than zero queries — the point is that the annotated
        # count query and the per-category product queries are gone.
        self.assertLessEqual(len(warm.captured_queries), 1)
        self.assertLess(len(warm.captured_queries), len(cold.captured_queries))
        self.assertEqual(first.data, second.data)

    def test_light_variant_drops_the_per_category_product_query(self):
        full = self.client.get('/api/categories/')
        cache.clear()
        light = self.client.get('/api/categories/?light=1')

        self.assertIn('homepage_products', full.data[0])
        self.assertNotIn('homepage_products', light.data[0])
        # The fields every caller actually reads survive.
        for field in ('id', 'name', 'name_en', 'slug', 'product_count'):
            self.assertIn(field, light.data[0])

    def test_light_and_full_do_not_share_a_cache_entry(self):
        self.client.get('/api/categories/?light=1')
        full = self.client.get('/api/categories/')
        self.assertIn('homepage_products', full.data[0])

    def test_response_is_marked_cacheable(self):
        res = self.client.get('/api/categories/')
        self.assertIn('max-age', res['Cache-Control'])

    def test_a_new_category_invalidates_the_cache(self):
        before = len(self.client.get('/api/categories/').data)
        Category.objects.create(name_en='Home', name_rw='Home', slug='home')
        after = len(self.client.get('/api/categories/').data)
        self.assertEqual(after, before + 1)


class VendorPayoutExposureTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.category = Category.objects.create(name_en='Phones', name_rw='Telefoni', slug='phones')
        self.user, self.shop = _make_shop(handle='payoutshop')
        self.products = _make_products(self.user, self.category, count=2)

    def test_product_list_does_not_publish_payout_details(self):
        res = self.client.get('/api/products/?page_size=5')
        row = (res.data.get('results') or res.data)[0]

        for field in ('vendor_email', 'vendor_payment_phone', 'vendor_payment_name'):
            self.assertNotIn(field, row)
        profile = row.get('vendor_profile') or {}
        for field in ('email', 'payment_phone', 'payment_name'):
            self.assertNotIn(field, profile)

    def test_product_detail_keeps_them_for_checkout(self):
        res = self.client.get(f'/api/products/{self.products[0].id}/')
        self.assertEqual(res.data['vendor_payment_phone'], '0788000000')
        self.assertEqual(res.data['vendor_payment_name'], 'Test Payout Name')

    def test_shop_list_does_not_publish_payout_details(self):
        res = self.client.get('/api/shops/')
        rows = res.data.get('results') or res.data
        if not rows:
            self.skipTest('no publicly visible shop in this fixture')
        for field in ('payment_phone', 'payment_name', 'tin_number', 'tin_file'):
            self.assertNotIn(field, rows[0])

    def test_payment_details_endpoint_serves_checkout(self):
        res = self.client.get(f'/api/shops/{self.user.id}/payment-details/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['payment_phone'], '0788000000')
        self.assertEqual(res.data['payment_name'], 'Test Payout Name')
        self.assertEqual(res.data['shop_name'], 'Test Shop')

    def test_payment_details_404s_for_an_unknown_vendor(self):
        res = self.client.get('/api/shops/99999/payment-details/')
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)


class ShopProductFilterTests(APITestCase):
    """The filters that let the shop page load its grid without waiting."""

    def setUp(self):
        cache.clear()
        self.category = Category.objects.create(name_en='Phones', name_rw='Telefoni', slug='phones')
        self.user_a, self.shop_a = _make_shop(handle='shopa', shop_name='Shop A', email='a@test.rw')
        self.user_b, self.shop_b = _make_shop(handle='shopb', shop_name='Shop B', email='b@test.rw')
        _make_products(self.user_a, self.category, count=3)
        _make_products(self.user_b, self.category, count=2)

    def _ids(self, response):
        rows = response.data.get('results') or response.data
        return {row['id'] for row in rows}

    def test_handle_filter_returns_only_that_shop(self):
        res = self.client.get('/api/products/?handle=shopa&page_size=50')
        expected = set(Product.objects.filter(vendor=self.user_a).values_list('id', flat=True))
        self.assertEqual(self._ids(res), expected)

    def test_handle_filter_ignores_case(self):
        """Handles are stored as the vendor typed them; URLs are not."""
        res = self.client.get('/api/products/?handle=ShopA&page_size=50')
        self.assertEqual(len(self._ids(res)), 3)

    def test_profile_filter_takes_the_vendor_profile_id(self):
        res = self.client.get(f'/api/products/?profile={self.shop_b.id}&page_size=50')
        expected = set(Product.objects.filter(vendor=self.user_b).values_list('id', flat=True))
        self.assertEqual(self._ids(res), expected)
